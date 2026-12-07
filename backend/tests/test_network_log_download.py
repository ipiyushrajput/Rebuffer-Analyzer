"""A finished run's network log downloads without holding the request.

It is served from storage when the run filed it. When it is missing, a small one is built in
the request and a large one is prepared in the background: 202 with Retry-After, then served
from storage. Building a large log inside the request outlasted the load balancer's idle
timeout and held the server, which nginx reported as 503.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import uuid
import zlib
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api import reports as reports_api
from app.db import session as db_session
from app.db.models import Job, ManifestBody, ManifestPoll
from app.main import create_app
from app.reports import artifacts


@pytest.fixture()
def api() -> Iterator[TestClient]:
    with TestClient(create_app()) as client:
        yield client


async def _finished_run(polls: int) -> str:
    job_id = uuid.uuid4().hex
    now = dt.datetime.now(dt.UTC)
    async with db_session.session_scope() as session:
        session.add(Job(id=job_id, type="aging", status="COMPLETED", params={}, channel_name="C"))
    async with db_session.session_scope() as session:
        session.add(
            ManifestBody(job_id=job_id, body_hash="h", size=7, body=zlib.compress(b"#EXTM3U"))
        )
        for seq in range(1, polls + 1):
            session.add(
                ManifestPoll(
                    job_id=job_id,
                    seq=seq,
                    ts=now,
                    variant="v1",
                    url="https://cdn.test/v1.m3u8",
                    status=200,
                    body_hash="h",
                )
            )
    return job_id


async def test_a_large_missing_log_is_prepared_then_served_from_storage(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reports_api, "PREPARE_ABOVE_POLLS", 3)
    job_id = await _finished_run(polls=5)

    first = api.get(f"/api/jobs/{job_id}/network-log.zip?check=true")
    assert first.status_code == 202
    assert first.headers["retry-after"] == str(reports_api.RETRY_AFTER_S)
    assert first.json()["preparing"] is True

    for _ in range(200):
        if not artifacts.preparing(job_id):
            break
        await asyncio.sleep(0.02)
    assert await artifacts.find(job_id, artifacts.NETWORK_LOG) is not None

    ready = api.get(f"/api/jobs/{job_id}/network-log.zip?check=true")
    assert ready.status_code == 200 and ready.json() == {"ready": True}
    download = api.get(f"/api/jobs/{job_id}/network-log.zip")
    assert download.status_code == 200
    assert download.content[:2] == b"PK"


async def test_a_small_missing_log_is_built_in_the_request(api: TestClient) -> None:
    job_id = await _finished_run(polls=2)
    assert api.get(f"/api/jobs/{job_id}/network-log.zip?check=true").json() == {"ready": True}
    download = api.get(f"/api/jobs/{job_id}/network-log.zip")
    assert download.status_code == 200
    assert download.content[:2] == b"PK"


def test_a_run_without_polls_says_so(api: TestClient) -> None:
    response = api.get(f"/api/jobs/{uuid.uuid4().hex}/network-log.zip?check=true")
    assert response.status_code == 404
