"""A finished run's files land in object storage, one folder per channel, and are served from there.

Local storage is the development path and S3 behind CloudFront the production one; both are
exercised. S3 runs against moto, so nothing reaches AWS.
"""

from __future__ import annotations

import io
import os
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_settings
from app.db import session as db_session
from app.db.models import Job, Report
from app.main import create_app
from app.storage import get_storage, reset_storage
from tests.fixtures.server import FixtureServer, build_simple_channel


@pytest.fixture(autouse=True)
def api() -> Iterator[TestClient]:
    with TestClient(create_app()) as client:
        yield client


@pytest.fixture()
def local_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    settings = get_settings()
    monkeypatch.setattr(settings, "rba_storage_backend", "local")
    monkeypatch.setattr(settings, "rba_storage_dir", tmp_path / "store")
    monkeypatch.setattr(settings, "rba_recordings_dir", tmp_path / "recordings")
    reset_storage()
    yield tmp_path / "store"
    reset_storage()


async def _recorded_run(origin: FixtureServer, name: str = "Archive Channel") -> str:
    from app.api.schemas import JobOptionsIn
    from app.jobs.manager import job_manager

    url = build_simple_channel(origin, variant_count=1, segment_count=4)
    await job_manager.start()
    handle = await job_manager.submit(
        job_type="realtime",
        playback_url=url,
        channel_name=name,
        options=JobOptionsIn(record_stream=True).to_session_options(
            duration_s=4.0, default_record=False
        ),
    )
    assert handle.task is not None
    await handle.task
    await job_manager.drain_archives()
    return handle.id


async def _prefix(job_id: str) -> str:
    async with db_session.session_scope() as session:
        row = await session.get(Job, job_id)
        assert row is not None and row.storage_prefix
        return row.storage_prefix


async def test_a_finished_run_files_its_archives_under_its_channel_folder(
    origin: FixtureServer, local_store: Path
) -> None:
    from app.api.reports import job_recording, job_recording_archive, network_log_archive

    job_id = await _recorded_run(origin)
    prefix = await _prefix(job_id)
    keys = {o.key for o in await get_storage().list_keys(prefix)}

    assert prefix.startswith("channels/archive-channel-")
    assert f"{prefix}/archives/network-log.zip" in keys
    assert f"{prefix}/archives/evidence.zip" in keys
    assert f"{prefix}/recording/full/recording.zip" in keys
    assert f"{prefix}/recording/full/index.jsonl" in keys
    # The recording moved: the analyzer host keeps no copy once the run has ended.
    assert not (get_settings().rba_recordings_dir / job_id).exists()

    state = await job_recording(job_id)
    assert state["available"] and state["stored"] and state["mode"] == "full"

    response = await network_log_archive(job_id)
    assert isinstance(response, StreamingResponse)
    body = b"".join([chunk async for chunk in response.body_iterator])  # type: ignore[misc]
    assert zipfile.ZipFile(io.BytesIO(body)).testzip() is None
    assert isinstance(await job_recording_archive(job_id), StreamingResponse)


async def test_a_run_replays_from_a_recording_that_moved_to_storage(
    origin: FixtureServer, local_store: Path
) -> None:
    from app.api.replay import replay_job
    from app.jobs.manager import job_manager

    job_id = await _recorded_run(origin, name="Replay From Storage")
    for path in list(origin.routes):
        origin.remove(path)

    started = await replay_job(job_id)
    handle = job_manager.get(started["job_id"])
    assert handle is not None and handle.task is not None
    result = await handle.task

    assert started["recorded"] is True
    assert result.replay["gaps"] == 0, result.replay["gap_examples"]
    assert result.replay["segments_timed"] + result.replay["segments_untimed"] > 0


async def test_deleting_a_run_removes_its_storage_folder(
    origin: FixtureServer, local_store: Path
) -> None:
    from app.jobs import purge

    job_id = await _recorded_run(origin, name="Deleted Channel")
    prefix = await _prefix(job_id)
    assert await get_storage().list_keys(prefix)

    purged = await purge.purge_job(job_id)

    assert purged is not None and purged.files > 0
    assert await get_storage().list_keys(prefix) == []


@pytest.fixture()
def s3_cdn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from moto import mock_aws

    os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    settings = get_settings()
    with mock_aws():
        import boto3

        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="streamlens-prod")
        monkeypatch.setattr(settings, "rba_storage_backend", "s3")
        monkeypatch.setattr(settings, "rba_s3_bucket", "streamlens-prod")
        monkeypatch.setattr(settings, "rba_s3_region", "us-east-1")
        monkeypatch.setattr(settings, "rba_cdn_base_url", "https://d222.cloudfront.net")
        monkeypatch.setattr(settings, "rba_report_storage", "storage")
        monkeypatch.setattr(settings, "rba_recordings_dir", tmp_path / "recordings")
        reset_storage()
        yield
        reset_storage()


async def test_on_s3_downloads_are_streamed_by_the_server_and_never_show_the_cdn(
    origin: FixtureServer, s3_cdn: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.reports import download_report, evidence_bundle, network_log_archive
    from app.config import get_settings
    from app.jobs.manager import job_manager
    from app.reports import service

    job_id = await _recorded_run(origin, name="Cdn Channel")
    prefix = await _prefix(job_id)
    await job_manager.drain_archives()

    # By default the server reads the object and streams it: no CloudFront address leaves.
    response = await network_log_archive(job_id)
    assert isinstance(response, StreamingResponse)
    assert "cloudfront" not in str(response.headers).lower()
    assert isinstance(await evidence_bundle(job_id), StreamingResponse)

    # Only when a deployment turns CDN downloads on is the browser sent to CloudFront.
    monkeypatch.setattr(get_settings(), "rba_cdn_downloads", True)
    redirected = await network_log_archive(job_id)
    assert isinstance(redirected, RedirectResponse)
    assert redirected.headers["location"] == (
        f"https://d222.cloudfront.net/{prefix}/archives/network-log.zip"
    )
    monkeypatch.setattr(get_settings(), "rba_cdn_downloads", False)

    handle = job_manager.get(job_id)
    assert handle is not None and handle.result is not None
    await service.generate(handle, fmt="html")
    async with db_session.session_scope() as session:
        report = (
            await session.execute(
                select(Report.id, Report.content, Report.storage_key)
                .where(Report.job_id == job_id)
                .order_by(Report.id.desc())
            )
        ).first()
    assert report is not None
    assert report.content is None, "the bytes are in storage, not in the row"
    assert report.storage_key and report.storage_key.startswith(f"{prefix}/reports/")
    download = await download_report(report.id, inline=False)
    assert isinstance(download, StreamingResponse)
    # Viewed inline, the Reports tab reads it through the backend.
    inline = await download_report(report.id, inline=True)
    assert inline.body.startswith(b"<!")


# -- the Reports tab is where a run's files are ----------------------------------------------


async def test_a_finished_run_files_its_report_and_lists_every_download(
    origin: FixtureServer, local_store: Path
) -> None:
    from app.api.reports import job_downloads

    job_id = await _recorded_run(origin, name="Downloads Channel")
    async with db_session.session_scope() as session:
        formats = set(
            (await session.execute(select(Report.format).where(Report.job_id == job_id))).scalars()
        )
    assert "html" in formats, "the run filed its report when it ended, with nobody asking"

    listed = await job_downloads(job_id)
    assert listed["preparing"] is False
    assert listed["html"]["url"].startswith("/api/reports/")
    assert listed["network_log"]["available"] is True
    assert listed["recording"]["available"] is True
    for entry in ("evidence", "network_log", "recording"):
        assert listed[entry]["url"].startswith(f"/api/jobs/{job_id}/")
    assert "cloudfront" not in str(listed).lower()


async def test_while_a_run_is_being_filed_its_downloads_answer_preparing(
    origin: FixtureServer, local_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.reports import evidence_bundle, job_recording_archive, network_log_archive
    from app.reports import artifacts

    job_id = await _recorded_run(origin, name="Preparing Channel")
    # As in the seconds after a run stops, before its archives reach storage.
    monkeypatch.setattr(artifacts, "find", _nothing_stored)
    artifacts._archiving.add(job_id)
    try:
        for endpoint in (network_log_archive, evidence_bundle, job_recording_archive):
            answer = await endpoint(job_id, check=True)
            assert answer.status_code == 202, endpoint.__name__
            assert answer.headers["retry-after"]
    finally:
        artifacts._archiving.discard(job_id)


async def test_a_recording_left_on_the_host_is_moved_to_storage_not_built_in_the_request(
    origin: FixtureServer, local_store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.reports import job_recording_archive
    from app.reports import artifacts

    job_id = await _recorded_run(origin, name="Leftover Channel")
    moved: list[str] = []
    monkeypatch.setattr(artifacts, "find", _nothing_stored)
    monkeypatch.setattr(
        "app.reports.recording.recording_state", lambda root, job: {"available": True}
    )
    monkeypatch.setattr(artifacts, "prepare_recording", moved.append)

    answer = await job_recording_archive(job_id)
    assert answer.status_code == 202
    assert moved == [job_id]


async def _nothing_stored(job_id: str, name: str) -> None:
    return None


# -- no download address ends in .zip -------------------------------------------------------
# SMS's shared load balancer answers paths ending in `.zip` itself (503), so they never reach
# StreamLens. Every file the page offers has an address without an extension.


async def _streamed(response: object) -> bytes:
    assert isinstance(response, StreamingResponse), type(response)
    return b"".join([chunk async for chunk in response.body_iterator])  # type: ignore[misc]


async def test_on_s3_the_extension_free_addresses_serve_the_stored_objects(
    origin: FixtureServer, s3_cdn: None
) -> None:
    import boto3

    from app.api.reports import job_downloads, job_file

    job_id = await _recorded_run(origin, name="No Extension Channel")
    prefix = await _prefix(job_id)
    s3 = boto3.client("s3", region_name="us-east-1")

    for kind, key in (
        ("network-log", f"{prefix}/archives/network-log.zip"),
        ("evidence", f"{prefix}/archives/evidence.zip"),
        ("recording", f"{prefix}/recording/full/recording.zip"),
    ):
        stored = s3.get_object(Bucket="streamlens-prod", Key=key)["Body"].read()
        ready = await job_file(job_id, kind, check=True)
        assert ready.status_code == 200, kind
        served = await _streamed(await job_file(job_id, kind))
        assert served == stored, f"{kind} is the object stored in S3, byte for byte"

    listed = await job_downloads(job_id)
    for entry in ("evidence", "network_log", "recording"):
        assert not listed[entry]["url"].endswith(".zip")
        assert listed[entry]["url"].startswith(f"/api/jobs/{job_id}/files/")


def test_the_extension_free_addresses_answer_through_the_api(api: TestClient) -> None:
    missing = api.get("/api/jobs/no-such-job/files/unknown")
    assert missing.status_code == 404
    assert api.get("/api/jobs/no-such-job/files/escalation").status_code == 400
    assert api.get("/api/jobs/no-such-job/files/network-log?check=true").status_code == 404
