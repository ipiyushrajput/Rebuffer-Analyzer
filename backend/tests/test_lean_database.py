"""A deployed StreamLens keeps no large file in its database, and none lingers on its disk."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import undefer

from app.config import Settings, get_settings
from app.db import session as db_session
from app.db.models import Job, Report
from app.jobs import retention
from app.main import create_app
from app.reports.service import move_reports_to_storage


@pytest.fixture()
def api() -> Iterator[TestClient]:
    with TestClient(create_app()) as client:
        yield client


@pytest.mark.parametrize(
    ("env", "expected"),
    [("local", "database"), ("dev", "storage"), ("stg", "storage"), ("prd", "storage")],
)
def test_report_bytes_leave_the_database_outside_local(env: str, expected: str) -> None:
    settings = Settings(rba_env=env, rba_report_storage="auto")
    assert settings.report_storage == expected
    assert settings.reports_in_database is (expected == "database")
    assert settings.reports_in_storage is (expected == "storage")


def test_an_explicit_choice_outranks_auto() -> None:
    assert Settings(rba_env="prd", rba_report_storage="database").report_storage == "database"


async def test_reports_already_in_the_database_move_to_storage(api: TestClient) -> None:
    job_id = uuid.uuid4().hex
    async with db_session.session_scope() as session:
        session.add(Job(id=job_id, type="realtime", status="COMPLETED", params={}))
    async with db_session.session_scope() as session:
        row = Report(
            job_id=job_id,
            channel_name="Moved Channel",
            format="html",
            content=b"<!doctype html>moved",
            size_bytes=20,
        )
        session.add(row)
        await session.flush()
        report_id = row.id

    moved, size = await move_reports_to_storage()

    assert moved >= 1 and size >= 20
    async with db_session.session_scope() as session:
        stored = await session.get(Report, report_id, options=[undefer(Report.content)])
        assert stored is not None
        assert stored.content is None, "the bytes left the database"
        assert stored.storage_key and stored.storage_key.endswith(".html")
    download = api.get(f"/api/reports/{report_id}/download")
    assert download.status_code == 200
    assert download.content == b"<!doctype html>moved"
    # Running it again moves nothing more.
    assert (await move_reports_to_storage())[0] == 0


def test_health_states_the_database_size(api: TestClient) -> None:
    size = api.get("/api/health").json()["database_size"]
    assert set(size) >= {"available"}


async def test_with_s3_an_orphaned_recording_folder_does_not_stay_on_the_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Remote:
        """Any storage that is not this host's disk."""

    monkeypatch.setattr(get_settings(), "rba_recordings_dir", tmp_path)
    monkeypatch.setattr("app.storage.get_storage", lambda: Remote())
    orphan = tmp_path / uuid.uuid4().hex
    (orphan / "v0").mkdir(parents=True)
    (orphan / "v0" / "1.ts").write_bytes(b"x")

    result = retention.PassResult()
    await retention._sweep_leftovers(set(), result)

    assert not orphan.exists()
    assert result.removed.get("leftovers") == 1


def test_findings_keep_at_most_five_evidence_samples() -> None:
    from app.analysis.rules.base import Finding

    assert Finding.MAX_EVIDENCE == 5
