"""One 30-day retention for everything, deleted in chunks, by one instance at a time."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import get_settings
from app.db import session as db_session
from app.db.chunked import delete_in_chunks
from app.db.models import (
    Batch,
    BatchItem,
    BatchLog,
    CascadaSample,
    Finding,
    Job,
    ManifestBody,
    ManifestPoll,
    PlayerSample,
    Report,
    SegmentSample,
    SettingRow,
)
from app.jobs import retention
from app.main import create_app

NOW = dt.datetime.now(dt.UTC)
OLD = NOW - dt.timedelta(days=45)
RECENT = NOW - dt.timedelta(days=3)


@pytest.fixture(autouse=True)
def api() -> Iterator[TestClient]:
    with TestClient(create_app()) as client:
        yield client


async def _count(model: Any, *where: Any) -> int:
    async with db_session.session_scope() as session:
        return int(await session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


async def _run(*, finished: dt.datetime, status: str = "COMPLETED", samples: int = 3) -> str:
    job_id = uuid.uuid4().hex
    async with db_session.session_scope() as session:
        session.add(
            Job(
                id=job_id,
                type="aging",
                status=status,
                params={},
                created_at=finished - dt.timedelta(hours=1),
                finished_at=finished if status == "COMPLETED" else None,
            )
        )
    async with db_session.session_scope() as session:
        session.add(
            Finding(
                job_id=job_id,
                rule_id="SEQ-001",
                stream_layer="master",
                layer="DELIVERY",
                severity="ERROR",
                owner="CDN",
                title="t",
                detail="d",
                root_cause="r",
                fix="f",
                evidence=[],
            )
        )
        session.add(Report(job_id=job_id, format="html", content=b"x" * 1000))
        for index in range(samples):
            session.add(
                SegmentSample(
                    job_id=job_id,
                    variant="v",
                    ts=finished,
                    uri=f"s{index}.ts",
                    uri_hash=f"h{index}",
                )
            )
            session.add(PlayerSample(job_id=job_id, ts=finished, event="stall"))
    return job_id


async def _exists(job_id: str) -> bool:
    async with db_session.session_scope() as session:
        return await session.get(Job, job_id) is not None


async def test_a_run_past_retention_goes_whole_and_a_recent_one_stays() -> None:
    old = await _run(finished=OLD)
    recent = await _run(finished=RECENT)

    result = await retention.run_pass(force=True)

    assert result.days == 30
    assert not await _exists(old)
    assert await _count(Finding, Finding.job_id == old) == 0
    assert await _count(Report, Report.job_id == old) == 0
    assert await _count(SegmentSample, SegmentSample.job_id == old) == 0
    assert await _count(PlayerSample, PlayerSample.job_id == old) == 0
    assert await _exists(recent)
    assert await _count(SegmentSample, SegmentSample.job_id == recent) == 3


async def test_a_running_job_is_never_touched() -> None:
    running = await _run(finished=OLD, status="RUNNING")
    await retention.run_pass(force=True)
    assert await _exists(running)


async def test_old_samples_of_a_recent_run_go_and_its_new_ones_stay() -> None:
    job_id = await _run(finished=RECENT, samples=2)
    async with db_session.session_scope() as session:
        session.add(SegmentSample(job_id=job_id, variant="v", ts=OLD, uri="old.ts", uri_hash="o"))
    await retention.run_pass(force=True)
    assert await _exists(job_id)
    assert await _count(SegmentSample, SegmentSample.job_id == job_id) == 2


async def test_old_polls_and_their_bodies_go() -> None:
    job_id = await _run(finished=RECENT, samples=0)
    async with db_session.session_scope() as session:
        session.add(ManifestBody(job_id=job_id, body_hash="h-old", size=1, body=b"x"))
        session.add(
            ManifestPoll(
                job_id=job_id, seq=1, ts=OLD, variant="v", url="u", body_hash="h-old", pinned=True
            )
        )
    await retention.run_pass(force=True)
    assert await _count(ManifestPoll, ManifestPoll.job_id == job_id) == 0
    assert await _count(ManifestBody, ManifestBody.job_id == job_id) == 0


async def test_finished_batches_and_cascada_samples_expire_too() -> None:
    old_batch, live_batch = uuid.uuid4().hex, uuid.uuid4().hex
    async with db_session.session_scope() as session:
        session.add(
            Batch(id=old_batch, country="US", status="COMPLETED", created_at=OLD, finished_at=OLD)
        )
        session.add(Batch(id=live_batch, country="US", status="SCANNING", created_at=OLD))
    async with db_session.session_scope() as session:
        session.add(BatchItem(batch_id=old_batch, service_id="S1", channel_name="c"))
        session.add(BatchLog(batch_id=old_batch, message="m", at=OLD))
        session.add(
            CascadaSample(
                service_id="OLD1", channel_name="c", window_from=1, window_to=2, fetched_at=OLD
            )
        )
        session.add(
            CascadaSample(
                service_id="NEW1", channel_name="c", window_from=1, window_to=2, fetched_at=RECENT
            )
        )

    await retention.run_pass(force=True)

    assert await _count(Batch, Batch.id == old_batch) == 0
    assert await _count(BatchItem, BatchItem.batch_id == old_batch) == 0
    assert await _count(BatchLog, BatchLog.batch_id == old_batch) == 0
    assert await _count(Batch, Batch.id == live_batch) == 1, "a running batch is kept"
    assert await _count(CascadaSample, CascadaSample.service_id == "OLD1") == 0
    assert await _count(CascadaSample, CascadaSample.service_id == "NEW1") == 1


async def test_the_retention_chosen_in_settings_is_the_one_in_force() -> None:
    job_id = await _run(finished=NOW - dt.timedelta(days=10))
    async with db_session.session_scope() as session:
        row = await session.get(SettingRow, "preferences")
        before = dict(row.value) if row is not None else None
        if row is None:
            session.add(SettingRow(key="preferences", value={"sample_retention_days": 7}))
        else:
            row.value = {**row.value, "sample_retention_days": 7}
    try:
        assert await retention.retention_days() == 7
        await retention.run_pass(force=True)
        assert not await _exists(job_id)
    finally:
        async with db_session.session_scope() as session:
            row = await session.get(SettingRow, "preferences")
            if row is not None:
                if before is None:
                    await session.delete(row)
                else:
                    row.value = before


async def test_an_invalid_stored_retention_falls_back_to_the_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "rba_retention_days", 30)
    async with db_session.session_scope() as session:
        row = await session.get(SettingRow, "preferences")
        before = dict(row.value) if row is not None else None
        if row is None:
            session.add(SettingRow(key="preferences", value={"sample_retention_days": 0}))
        else:
            row.value = {**row.value, "sample_retention_days": 0}
    try:
        assert await retention.retention_days() == 30
    finally:
        async with db_session.session_scope() as session:
            row = await session.get(SettingRow, "preferences")
            if row is not None:
                if before is None:
                    await session.delete(row)
                else:
                    row.value = before


async def test_one_instance_claims_each_hour() -> None:
    async with db_session.session_scope() as session:
        row = await session.get(SettingRow, retention.CLAIM_KEY)
        if row is not None:
            await session.delete(row)
    assert await retention.claim("instance-a") is True
    assert await retention.claim("instance-b") is False, "the hour is already claimed"
    assert (await retention.run_pass()).ran is False
    # Once the claim is stale, the next instance takes it.
    async with db_session.session_scope() as session:
        row = await session.get(SettingRow, retention.CLAIM_KEY)
        assert row is not None
        row.updated_at = NOW - dt.timedelta(hours=2)
    assert await retention.claim("instance-b") is True


async def test_rows_go_a_chunk_at_a_time() -> None:
    job_id = await _run(finished=RECENT, samples=25)
    removed = await delete_in_chunks(SegmentSample, SegmentSample.job_id == job_id, chunk=10)
    assert removed == 25
    assert await _count(SegmentSample, SegmentSample.job_id == job_id) == 0


def test_every_retention_defaults_to_thirty_days() -> None:
    settings = get_settings()
    assert settings.rba_retention_days == 30
    assert settings.sample_retention_days == 30
    assert settings.pinned_retention_days == 30
