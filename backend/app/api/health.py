"""Health endpoint.

Reports what the analyzer can and cannot do right now. When a dependency is absent the
response says so as a fact, and the analysis layer records the corresponding INFO finding
rather than reporting a check as clean that never ran.
"""

from __future__ import annotations

import shutil
from typing import Any

from fastapi import APIRouter

from app.config import get_settings, get_thresholds
from app.db import session as db_session
from app.drm import decrypt
from app.media import ffprobe

router = APIRouter(tags=["health"])

VERSION = "1.0.0"


def _playwright_status() -> dict[str, Any]:
    try:
        from playwright.async_api import async_playwright  # noqa: F401
    except ImportError:
        return {"installed": False, "detail": "playwright is not installed; PDF export is off"}
    return {"installed": True, "detail": "PDF export renders the same HTML report"}


async def _schema_status() -> dict[str, Any]:
    """Whether the database has the columns this build writes.

    Degrading on drift is the point: the rail is the only place an operator looks before
    wondering why a run produced no samples, and a schema a migration behind refuses every
    write to the tables it touches.
    """
    drift = await db_session.schema_drift()
    if not drift:
        return {"ok": True, "detail": "the database has every column this build writes"}
    return {
        "ok": False,
        "detail": (
            f"{db_session.describe_drift(drift)}. Writes to those tables are refused until "
            f"the migration is applied — {db_session.MIGRATION_COMMAND}."
        ),
        "missing": drift,
    }


def _mp4decrypt_status() -> dict[str, Any]:
    """Bento4, which is how a `cbcs` track is decrypted and the only way it is.

    `ok` is always true: `cenc` — every TV Plus channel measured so far — is decrypted in
    process with no binary at all, so a host without Bento4 is a working deployment, not a
    degraded one. What it cannot do is read the payload of a `cbcs` channel, and each such
    rendition says so for itself through INFO-001 and the report's protection table.
    """
    path = decrypt.mp4decrypt_path()
    return {
        "ok": True,
        "installed": path is not None,
        "path": path,
        "detail": (
            "cbcs tracks are decrypted with Bento4"
            if path
            else "cenc is decrypted in process; cbcs tracks are reported as not decryptable"
        ),
    }


@router.get("/health")
async def health() -> dict[str, Any]:
    binaries = ffprobe.binaries()
    database = await db_session.healthcheck()
    settings = get_settings()

    checks = {
        "ffmpeg": {"installed": bool(binaries.ffmpeg), "path": binaries.ffmpeg},
        "ffprobe": {"installed": bool(binaries.ffprobe), "path": binaries.ffprobe},
        "playwright": _playwright_status(),
        "mp4decrypt": _mp4decrypt_status(),
        "database": database,
        "schema": await _schema_status(),
        "storage": await _storage_status(),
    }
    degraded = [name for name, value in checks.items() if not _is_ok(value)]

    return {
        "status": "ok" if not degraded else "degraded",
        "version": VERSION,
        "environment": settings.environment.name,
        # Whether visitors must hold a valid SMS login (every environment but local).
        "login_required": settings.login_required,
        "degraded": degraded,
        "checks": checks,
        "limits": {
            "max_concurrent_jobs": settings.rba_max_concurrent_jobs,
            "bulk_default_concurrency": settings.rba_bulk_default_concurrency,
            "per_host_connections": settings.rba_per_host_connections,
        },
        "thresholds": get_thresholds().model_dump(mode="json"),
        # How big the database is and which tables make it so; read at most every 10 minutes.
        "database_size": await _database_size(),
    }


_size_cache: tuple[float, dict[str, Any]] | None = None
SIZE_CHECK_TTL_S = 600.0


async def _database_size() -> dict[str, Any]:
    """Total size and the largest tables, from MySQL's own accounting (no table is scanned)."""
    global _size_cache
    import time

    from sqlalchemy import text

    now = time.monotonic()
    if _size_cache is not None and now - _size_cache[0] < SIZE_CHECK_TTL_S:
        return _size_cache[1]
    settings = get_settings()
    answer: dict[str, Any] = {"available": False}
    try:
        if settings.db_engine.lower() in ("mysql", "mariadb"):
            async with db_session.session_scope() as session:
                rows = (
                    await session.execute(
                        text(
                            "SELECT table_name, COALESCE(data_length, 0) + "
                            "COALESCE(index_length, 0) FROM information_schema.tables "
                            "WHERE table_schema = DATABASE() ORDER BY 2 DESC"
                        )
                    )
                ).all()
            tables = {str(name): int(size or 0) for name, size in rows}
            answer = {
                "available": True,
                "total_bytes": sum(tables.values()),
                "largest": dict(list(tables.items())[:8]),
            }
        elif settings.db_engine.lower() in ("sqlite", ""):
            path = settings.rba_data_dir / "rba.db"
            if path.exists():
                answer = {"available": True, "total_bytes": path.stat().st_size, "largest": {}}
    except Exception as exc:  # a size we cannot read never degrades health
        answer = {"available": False, "error": type(exc).__name__}
    _size_cache = (now, answer)
    return answer


_storage_cache: tuple[float, dict[str, Any]] | None = None
STORAGE_CHECK_TTL_S = 60.0


async def _storage_status() -> dict[str, Any]:
    """Whether object storage answers: one HEAD request a minute at most.

    The rail polls this endpoint; probing S3 on every poll would cost a request each time, so
    the answer is cached. A missing object is a successful answer; an error is not.
    """
    global _storage_cache
    import time

    from app.storage import get_storage

    now = time.monotonic()
    if _storage_cache is not None and now - _storage_cache[0] < STORAGE_CHECK_TTL_S:
        return _storage_cache[1]
    try:
        storage = get_storage()
        status = {**storage.describe(), "ok": True}
        await storage.size("healthcheck/probe")
    except Exception as exc:
        status = {"ok": False, "error": type(exc).__name__}
    _storage_cache = (now, status)
    return status


def _is_ok(value: dict[str, Any]) -> bool:
    if "ok" in value:
        return bool(value["ok"])
    return bool(value.get("installed"))


@router.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "alive"}


@router.get("/health/ready")
async def ready() -> dict[str, Any]:
    database = await db_session.healthcheck()
    return {
        "ready": bool(database["ok"]),
        "database": database,
        "ffprobe": bool(shutil.which("ffprobe")),
    }
