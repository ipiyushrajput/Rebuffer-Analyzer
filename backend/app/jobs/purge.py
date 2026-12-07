"""Deleting a finished run, and everything it wrote, in one place.

Analysed channels, the aging job list and the bulk list all delete runs. They delete the same
things — the job row, its measurements, its poll log, its reports and its recording — so they
all go through here, and a table added to a run's footprint is added once.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, select

from app.config import get_settings
from app.db import session as db_session
from app.db.chunked import delete_in_chunks
from app.db.models import (
    BulkItem,
    ManifestBody,
    ManifestPoll,
    PlayerSample,
    PlaylistSample,
    PlaylistSnapshot,
    Report,
    SegmentSample,
    VirtualBufferSample,
)
from app.db.models import Finding as FindingRow
from app.db.models import Incident as IncidentRow
from app.db.models import Job as JobRow
from app.jobs.manager import job_manager
from app.storage import get_storage

# Every table a run writes rows to, keyed by `job_id`.
SAMPLE_TABLES = (
    PlaylistSample,
    SegmentSample,
    PlayerSample,
    VirtualBufferSample,
    PlaylistSnapshot,
    FindingRow,
    IncidentRow,
    # The poll log goes with the run it recorded.
    ManifestPoll,
    ManifestBody,
)

RUNNING = ("RUNNING", "PENDING")

logger = logging.getLogger(__name__)

# How long a Delete request waits for its purge before answering 202 and letting it finish in
# the background. Well inside the ALB's 60 s idle timeout and the DB pool timeout.
REQUEST_BUDGET_S = 10.0
PENDING = "pending"
_background: dict[str, asyncio.Task[Purged | None]] = {}


def deleting() -> set[str]:
    """Runs whose deletion is still going in the background; listings leave them out."""
    return {job_id for job_id, task in _background.items() if not task.done()}


def _finished(job_id: str, task: asyncio.Task[Purged | None]) -> None:
    _background.pop(job_id, None)
    if not task.cancelled() and task.exception() is not None:
        # The retention pass deletes it later; the failure is stated, never swallowed.
        logger.error("deleting run %s failed", job_id, exc_info=task.exception())


async def purge_within_budget(
    job_id: str, run: Callable[[], Awaitable[Purged | None]]
) -> Purged | str | None:
    """Start a purge and wait for it up to `REQUEST_BUDGET_S`; `PENDING` when it runs on.

    A day-long aging run is millions of rows; the request answers in time either way, and a
    second Delete of the same run while it is going joins the first rather than racing it.
    """
    task = _background.get(job_id)
    if task is None or task.done():
        task = asyncio.ensure_future(run())
        _background[job_id] = task
        task.add_done_callback(functools.partial(_finished, job_id))
    try:
        return await asyncio.wait_for(asyncio.shield(task), REQUEST_BUDGET_S)
    except TimeoutError:
        return PENDING


@dataclass
class Purged:
    jobs: int = 0
    reports: int = 0
    files: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "jobs_removed": self.jobs,
            "reports_removed": self.reports,
            "files_removed": self.files,
        }


def is_running(job_id: str) -> bool:
    handle = job_manager.get(job_id)
    return handle is not None and handle.status in RUNNING


async def purge_job(job_id: str) -> Purged | None:
    """Delete one run and everything it wrote. None when there is no such run.

    The caller refuses a running job first: deleting the rows under a run that is still
    writing them would leave it writing to nothing. Rows go a chunk per transaction
    (`app/db/chunked.py`): a day-long aging run is millions of samples, and one statement
    deleting them held a pooled connection and row locks long enough to fail the request.
    """
    purged = Purged()
    stored: list[str] = []
    async with db_session.session_scope() as session:
        found = (
            await session.execute(select(JobRow.storage_prefix).where(JobRow.id == job_id))
        ).first()
        if found is None:
            return None
        prefix = found[0]
        # Only the keys and paths: a report's bytes are a LONGBLOB and are never read to delete.
        reports = (
            await session.execute(
                select(Report.storage_key, Report.path).where(Report.job_id == job_id)
            )
        ).all()
    for storage_key, path in reports:
        purged.reports += 1
        if storage_key:
            stored.append(storage_key)
        # The bytes go with the row. A disk mirror, when one was configured, goes too.
        if path and Path(path).exists():
            Path(path).unlink(missing_ok=True)
            purged.files += 1
    for table in SAMPLE_TABLES:
        await delete_in_chunks(table, table.job_id == job_id)
    # A report row can carry megabytes, so its chunks are small.
    await delete_in_chunks(Report, Report.job_id == job_id, chunk=20)
    async with db_session.session_scope() as session:
        await session.execute(delete(JobRow).where(JobRow.id == job_id))
    purged.jobs = 1

    # The handle is dropped too, so a stopped run does not reappear in any listing.
    job_manager.jobs.pop(job_id, None)
    # Its folder in object storage — reports, recording and archives — goes with it.
    storage = get_storage()
    if prefix:
        purged.files += await storage.delete_prefix(prefix)
    for key in stored:
        if not prefix or not key.startswith(prefix + "/"):
            await storage.delete(key)
            purged.files += 1
    # And the recording, which is the one thing a run keeps on disk.
    recording = get_settings().rba_recordings_dir / job_id
    if recording.is_dir():
        shutil.rmtree(recording, ignore_errors=True)
    return purged


async def purge_batch(job_id: str) -> Purged | None:
    """Delete a bulk batch: every channel run it started, its item rows and itself."""
    async with db_session.session_scope() as session:
        if await session.get(JobRow, job_id) is None and job_manager.get(job_id) is None:
            return None
        children = (
            (await session.execute(select(JobRow.id).where(JobRow.parent_job_id == job_id)))
            .scalars()
            .all()
        )
    total = Purged()
    for child in [*children, *(h.id for h in job_manager.children(job_id))]:
        done = await purge_job(child)
        if done is not None:
            total.jobs += done.jobs
            total.reports += done.reports
            total.files += done.files
    await delete_in_chunks(BulkItem, BulkItem.bulk_job_id == job_id)
    own = await purge_job(job_id)
    job_manager.jobs.pop(job_id, None)
    if own is not None:
        total.jobs += own.jobs
        total.reports += own.reports
        total.files += own.files
    return total
