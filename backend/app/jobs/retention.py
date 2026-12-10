"""One retention policy for everything StreamLens keeps: 30 days by default.

Everything a run, a batch or a CASCADA scan leaves behind expires after `retention_days()`:

* a finished run older than that is deleted whole — job, findings, incidents, every sample
  table, its poll log, its reports (bytes included) and its folder in object storage — through
  the same `purge.purge_job` the Delete button uses;
* raw samples and ordinary polls of a run still within the window, but older than the sample
  retention (a long aging run), go on their own;
* finished batches with their channels and log, and the four CASCADA sample tables;
* recordings on local disk and objects in local storage. In S3 the bucket's lifecycle rules
  expire objects by their `retention` tag (docs/INFRA_REQUEST.md); deleting a run deletes its
  folder too, so S3 never depends on the rules alone.

Kept: settings, schedules, acknowledgements and engineers' finding feedback — small, and
configuration rather than history. A running job is never touched.

The pass deletes in chunks, a short transaction each (`app/db/chunked.py`), so it never holds
the database. It runs ten minutes after startup and then hourly, and on exactly one instance:
each pass is claimed with one conditional UPDATE on the `retention_pass` settings row, as the
batch scheduler claims a firing.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.db import session as db_session
from app.db.chunked import delete_in_chunks
from app.db.models import (
    Batch,
    BatchItem,
    BatchLog,
    CascadaDailySample,
    CascadaErrorSample,
    CascadaSample,
    CascadaViewershipSample,
    PlayerSample,
    PlaylistSample,
    PlaylistSnapshot,
    SegmentSample,
    SettingRow,
    VirtualBufferSample,
)
from app.db.models import Job as JobRow

logger = logging.getLogger(__name__)

CLAIM_KEY = "retention_pass"
PREFERENCES_KEY = "preferences"
PREFERENCE = "sample_retention_days"
FIRST_PASS_S = 600.0
PERIOD_S = 3600.0
# Runs deleted whole per pass; the rest wait for the next hour rather than one long pass.
RUNS_PER_PASS = 200
BATCHES_PER_PASS = 200
MIN_DAYS, MAX_DAYS = 1, 3650

RUNNING_JOB_STATES = ("RUNNING", "PENDING")
RUNNING_BATCH_STATES = ("QUEUED", "SCANNING", "ANALYSING", "REPORTING")


@dataclass(slots=True)
class PassResult:
    """What one pass removed, by kind; `ran` is False when another instance held the pass."""

    ran: bool = True
    days: int = 0
    removed: dict[str, int] = field(default_factory=dict)

    def add(self, kind: str, count: int) -> None:
        if count:
            self.removed[kind] = self.removed.get(kind, 0) + count

    @property
    def total(self) -> int:
        return sum(self.removed.values())


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def retention_days() -> int:
    """The retention in force: the value chosen in Settings, else RBA_RETENTION_DAYS."""
    fallback = get_settings().rba_retention_days
    try:
        async with db_session.session_scope() as session:
            row = await session.get(SettingRow, PREFERENCES_KEY)
        value = (row.value or {}).get(PREFERENCE) if row is not None else None
        days = int(value) if value is not None else fallback
    except Exception as exc:  # the database being away must not stop the default applying
        logger.warning("the retention preference could not be read: %s", type(exc).__name__)
        days = fallback
    return days if MIN_DAYS <= days <= MAX_DAYS else fallback


async def claim(owner: str, *, period_s: float = PERIOD_S) -> bool:
    """Take this hour's pass. Exactly one instance gets it, by one conditional UPDATE."""
    now = _now()
    stale = now - dt.timedelta(seconds=period_s * 0.9)
    try:
        async with db_session.session_scope() as session:
            result = await session.execute(
                update(SettingRow)
                .where(SettingRow.key == CLAIM_KEY, SettingRow.updated_at < stale)
                .values(updated_at=now, value={"owner": owner, "at": now.isoformat()})
                .execution_options(synchronize_session=False)
            )
            if int(getattr(result, "rowcount", 0) or 0) == 1:
                return True
            if await session.get(SettingRow, CLAIM_KEY) is not None:
                return False
            mark = {"owner": owner, "at": now.isoformat()}
            session.add(SettingRow(key=CLAIM_KEY, value=mark, updated_at=now))
        return True
    except IntegrityError:
        return False  # another instance inserted the row first


def _running_jobs() -> set[str]:
    from app.jobs.manager import job_manager

    return {
        job_id
        for job_id, handle in job_manager.jobs.items()
        if handle.status not in ("COMPLETED", "CANCELLED", "FAILED")
    }


async def _expire_runs(cutoff: dt.datetime, running: set[str], result: PassResult) -> None:
    from app.jobs import purge

    ended = func.coalesce(JobRow.finished_at, JobRow.created_at)
    async with db_session.session_scope() as session:
        rows = (
            await session.execute(
                select(JobRow.id, JobRow.type)
                .where(ended < cutoff, JobRow.status.not_in(RUNNING_JOB_STATES))
                .order_by(JobRow.created_at)
                .limit(RUNS_PER_PASS)
            )
        ).all()
    for job_id, kind in rows:
        if job_id in running:
            continue
        done = await (purge.purge_batch(job_id) if kind == "bulk" else purge.purge_job(job_id))
        if done is not None:
            result.add("runs", done.jobs)
            result.add("reports", done.reports)
            result.add("files", done.files)


async def _expire_samples(
    cutoff: dt.datetime, pinned_cutoff: dt.datetime, running: set[str], result: PassResult
) -> None:
    from app.jobs import manifest_log

    keep = sorted(running)
    for model in (PlaylistSample, SegmentSample, VirtualBufferSample, PlayerSample):
        conditions: list[Any] = [model.ts < cutoff]
        if keep:
            conditions.append(model.job_id.not_in(keep))
        result.add("samples", await delete_in_chunks(model, *conditions))
    snapshot: list[Any] = [PlaylistSnapshot.ts < cutoff, PlaylistSnapshot.pinned.is_(False)]
    if keep:
        snapshot.append(PlaylistSnapshot.job_id.not_in(keep))
    result.add("samples", await delete_in_chunks(PlaylistSnapshot, *snapshot))
    result.add(
        "polls",
        await manifest_log.purge(cutoff=cutoff, pinned_cutoff=pinned_cutoff, running=running),
    )


async def _expire_batches(cutoff: dt.datetime, result: PassResult) -> None:
    ended = func.coalesce(Batch.finished_at, Batch.created_at)
    async with db_session.session_scope() as session:
        ids = list(
            (
                await session.execute(
                    select(Batch.id)
                    .where(ended < cutoff, Batch.status.not_in(RUNNING_BATCH_STATES))
                    .limit(BATCHES_PER_PASS)
                )
            ).scalars()
        )
    if not ids:
        return
    await delete_in_chunks(BatchItem, BatchItem.batch_id.in_(ids))
    await delete_in_chunks(BatchLog, BatchLog.batch_id.in_(ids))
    result.add("batches", await delete_in_chunks(Batch, Batch.id.in_(ids)))


async def _expire_cascada(cutoff: dt.datetime, result: PassResult) -> None:
    for model in (
        CascadaSample,
        CascadaDailySample,
        CascadaErrorSample,
        CascadaViewershipSample,
    ):
        result.add("cascada", await delete_in_chunks(model, model.fetched_at < cutoff, chunk=500))


async def _expire_files(
    cutoff: dt.datetime, pinned_cutoff: dt.datetime, running: set[str], result: PassResult
) -> None:
    from app.analysis import recorder
    from app.storage import get_storage
    from app.storage.local import LocalStorage

    settings = get_settings()
    result.add(
        "recordings",
        await asyncio.to_thread(
            recorder.purge,
            settings.rba_recordings_dir,
            cutoff=cutoff,
            pinned_cutoff=pinned_cutoff,
            running=running,
        ),
    )
    storage = get_storage()
    if isinstance(storage, LocalStorage):
        result.add(
            "files",
            await storage.purge(
                standard_before=cutoff, pinned_before=pinned_cutoff, keep_before=cutoff
            ),
        )


async def _sweep_leftovers(running: set[str], result: PassResult) -> None:
    """With S3, a finished run's recording left on this host goes to storage, then away.

    A run normally moves its recording when it ends; a restart in between, or an upload that
    failed, leaves the folder behind. A folder whose run no longer exists is removed outright.
    """
    import shutil

    from app.reports import artifacts
    from app.storage import get_storage
    from app.storage.local import LocalStorage

    if isinstance(get_storage(), LocalStorage):
        return  # local storage is this host's disk: the age purge above covers it
    root = get_settings().rba_recordings_dir
    if not root.exists():
        return
    for directory in [d for d in root.iterdir() if d.is_dir() and d.name not in running]:
        async with db_session.session_scope() as session:
            found = (
                await session.execute(
                    select(JobRow.storage_prefix, JobRow.channel_name).where(
                        JobRow.id == directory.name
                    )
                )
            ).first()
        if found is None or not found[0]:
            await asyncio.to_thread(shutil.rmtree, directory, True)
            result.add("leftovers", 1)
            continue
        if await artifacts.archive_recording(directory.name, found[0], found[1]):
            result.add("leftovers", 1)


async def run_pass(*, force: bool = False) -> PassResult:
    """One retention pass over everything; claimed first unless `force` (tests, the CLI)."""
    from app.jobs.lease import instance_id

    if not force and not await claim(instance_id()):
        return PassResult(ran=False)
    settings = get_settings()
    days = await retention_days()
    now = _now()
    cutoff = now - dt.timedelta(days=days)
    sample_cutoff = now - dt.timedelta(days=settings.rba_sample_retention_days or days)
    pinned_cutoff = now - dt.timedelta(days=settings.rba_pinned_retention_days or days)
    running = _running_jobs()

    result = PassResult(days=days)
    steps = (
        ("runs", lambda: _expire_runs(cutoff, running, result)),
        ("samples", lambda: _expire_samples(sample_cutoff, pinned_cutoff, running, result)),
        ("batches", lambda: _expire_batches(cutoff, result)),
        ("cascada", lambda: _expire_cascada(cutoff, result)),
        ("files", lambda: _expire_files(sample_cutoff, pinned_cutoff, running, result)),
        ("leftovers", lambda: _sweep_leftovers(running, result)),
    )
    for name, step in steps:
        try:
            await step()
        except Exception:
            # One step failing never stops the others; the next pass retries it.
            logger.exception("retention: the %s step failed", name)
    if result.total:
        logger.info(
            "retention (%d days) removed %s",
            days,
            ", ".join(f"{count} {kind}" for kind, count in sorted(result.removed.items())),
        )
    return result


async def loop() -> None:
    """The pass, ten minutes after startup and then every hour, until cancelled."""
    await asyncio.sleep(FIRST_PASS_S)
    while True:
        try:
            await run_pass()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("retention pass failed")
        await asyncio.sleep(PERIOD_S)
