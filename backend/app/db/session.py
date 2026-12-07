"""Engine and session factory.

The connection string is built from `backend/.env` and never logged. `/api/health` reports
whether the database answers, and nothing about which host or user it answers as.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings
from app.db.models import Base

logger = logging.getLogger(__name__)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None

# Set at bootstrap so the final summary and /api/health can say which storage option is in
# use without revealing credentials.
schema_mode: str = "unknown"


def describe_error(exc: BaseException) -> str:
    """A database failure an operator can act on, with the credentials taken out.

    The class name alone is not enough to act on: a driver that will not import, a host that
    refuses the connection and a password that is wrong all arrive as one word, and the
    operator is left reading tracebacks to find out which. The message says which — but a
    SQLAlchemy error can quote the connection URL, so the configured password is removed
    from it first, in both its raw and percent-encoded spellings.
    """
    from urllib.parse import quote_plus

    message = f"{type(exc).__name__}: {exc}".strip()
    password = get_settings().db_password
    if not password:
        return message
    for secret in (password, quote_plus(password)):
        if secret:
            message = message.replace(secret, "***")
    return message


def engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = get_settings()
        sized: dict[str, Any] = {}
        if not settings.database_url.startswith("sqlite"):
            # Every running job writes samples through this pool, so it is sized for
            # RBA_MAX_CONCURRENT_JOBS plus the API rather than the driver's default of five.
            sized = {
                "pool_size": settings.rba_db_pool_size,
                "max_overflow": settings.rba_db_max_overflow,
                "pool_timeout": settings.rba_db_pool_timeout_s,
            }
        _engine = create_async_engine(
            settings.database_url,
            pool_pre_ping=True,
            pool_recycle=1800,
            echo=False,
            **sized,
        )
    return _engine


def session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(engine(), expire_on_commit=False)
    return _session_factory


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    async with session_factory()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


# Alembic's own bookkeeping table: a database built by the migrations always carries it.
ALEMBIC_VERSION_TABLE = "alembic_version"


def create_database_sql() -> str:
    """What a DBA runs when StreamLens's account may not create its database itself."""
    name = get_settings().db_name
    user = get_settings().db_user or "<DB_USER>"
    return (
        f"CREATE DATABASE IF NOT EXISTS `{name}` "
        "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
        f"GRANT ALL PRIVILEGES ON `{name}`.* TO '{user}'@'%';"
    )


async def _create_database() -> bool:
    """Create DB_NAME — and nothing else — when it is absent. True when this call created it.

    The only statement StreamLens ever sends to the server rather than to its own database:
    `CREATE DATABASE IF NOT EXISTS` for the configured name. It never drops, alters or reads
    another database; the existence check asks about this one name only.
    """
    settings = get_settings()
    engine_name = settings.db_engine.lower()
    server_engine = create_async_engine(settings.server_database_url, isolation_level="AUTOCOMMIT")
    try:
        async with server_engine.connect() as connection:
            if engine_name in ("mysql", "mariadb"):
                found = await connection.execute(
                    text(
                        "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA "
                        "WHERE SCHEMA_NAME = :name"
                    ),
                    {"name": settings.db_name},
                )
                if found.first() is not None:
                    return False
                await connection.execute(
                    text(
                        f"CREATE DATABASE IF NOT EXISTS `{settings.db_name}` "
                        "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                    )
                )
                return True
            exists = await connection.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": settings.db_name},
            )
            if exists.first() is not None:
                return False
            await connection.execute(text(f'CREATE DATABASE "{settings.db_name}"'))
            return True
    finally:
        await server_engine.dispose()


@dataclass(slots=True)
class DatabaseCheck:
    """Whether DB_NAME is ready for the migrations, and what to do when it is not."""

    ok: bool
    message: str
    created: bool = False
    tables: list[str] = field(default_factory=list)


def _table_names(connection: Any) -> list[str]:
    from sqlalchemy import inspect

    return sorted(inspect(connection).get_table_names())


async def prepare_database() -> DatabaseCheck:
    """Make DB_NAME ready for `alembic upgrade head`, before the backend ever starts on it.

    Creates the database when it is absent and the account is allowed to. Then refuses a
    database that holds tables but no `alembic_version`: it either belongs to another
    application — StreamLens's table names (`jobs`, `settings`, `channels`, ...) are generic,
    and `create_all` would adopt a same-named table — or it was built outside the migrations,
    which then fail on the first table. An empty database and one under Alembic are ready.
    """
    settings = get_settings()
    name = settings.db_name
    if settings.db_engine.lower() in ("sqlite", ""):
        return DatabaseCheck(ok=True, message="SQLite: the database is a file; nothing to create.")

    created = False
    try:
        created = await _create_database()
    except Exception as exc:
        return DatabaseCheck(
            ok=False,
            message=(
                f"The database `{name}` could not be created: {describe_error(exc)}\n"
                "Ask the DBA to run, then re-run deploy/install.sh:\n" + create_database_sql()
            ),
        )

    probe = create_async_engine(settings.database_url)
    try:
        async with probe.connect() as connection:
            tables = await connection.run_sync(_table_names)
    except Exception as exc:
        return DatabaseCheck(
            ok=False,
            created=created,
            message=f"The database `{name}` cannot be opened: {describe_error(exc)}",
        )
    finally:
        await probe.dispose()

    verb = "created" if created else "exists"
    if not tables:
        return DatabaseCheck(ok=True, created=created, message=f"Database `{name}` {verb}, empty.")
    if ALEMBIC_VERSION_TABLE in tables:
        return DatabaseCheck(
            ok=True,
            created=created,
            tables=tables,
            message=f"Database `{name}` {verb}, under migrations ({len(tables)} tables).",
        )
    shown = ", ".join(tables[:12]) + (f" and {len(tables) - 12} more" if len(tables) > 12 else "")
    return DatabaseCheck(
        ok=False,
        created=created,
        tables=tables,
        message=(
            f"The database `{name}` already holds {len(tables)} table(s) ({shown}) but no "
            f"`{ALEMBIC_VERSION_TABLE}`: the migrations did not build it. Nothing was changed.\n"
            f"If it belongs to another application, set DB_NAME to a database of StreamLens's "
            f"own in backend/.env.\n"
            f"If it is StreamLens's and holds nothing to keep, stop the backend "
            f"(systemctl stop rba-backend), drop and recreate `{name}`, and re-run "
            f"deploy/install.sh.\n"
            f"If it is StreamLens's and its data must stay, mark it as current: "
            f"alembic stamp head."
        ),
    )


async def ensure_database() -> str:
    """Create the `rba` database when the user is allowed to, otherwise fall back.

    Returns the mode that was used: ``database``, ``schema``, ``table_prefix`` or ``sqlite``.
    The fallback never touches another application's tables — it only adds tables whose
    names start with the configured prefix.
    """
    global schema_mode
    settings = get_settings()
    engine_name = settings.db_engine.lower()

    if engine_name in ("sqlite", ""):
        schema_mode = "sqlite"
        return schema_mode

    try:
        await _create_database()
        schema_mode = "database"
    except Exception as exc:
        logger.warning(
            "Dedicated database could not be created; RBA tables use the configured prefix. "
            "Reason: %s",
            describe_error(exc),
        )
        schema_mode = "table_prefix" if settings.db_table_prefix else "database"
    return schema_mode


async def create_all() -> None:
    async with engine().begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


# The last schema comparison and when it was taken, so `/api/health` can report the drift
# without inspecting the database on every poll — and so an operator who runs the migration
# sees the badge clear without restarting the backend.
_schema_drift: dict[str, list[str]] = {}
_schema_checked_at: float = 0.0
SCHEMA_CHECK_TTL_S = 60.0


def _inspect_drift(connection: Any) -> dict[str, list[str]]:
    from sqlalchemy import inspect as sa_inspect

    inspector = sa_inspect(connection)
    present = set(inspector.get_table_names())
    drift: dict[str, list[str]] = {}
    for table in Base.metadata.sorted_tables:
        if table.name not in present:
            # `create_all` makes a table that is absent, so this is not drift.
            continue
        live = {column["name"]: column for column in inspector.get_columns(table.name)}
        absent = [column.name for column in table.columns if column.name not in live]
        found = absent + narrow_columns(table, live)
        if found:
            drift[table.name] = found
    return drift


def narrow_columns(table: Any, live: dict[str, dict[str, Any]]) -> list[str]:
    """String columns the database holds narrower than the code writes them.

    A revision that widens a column changes nothing until it is run, and until then a value
    longer than the old width is refused — MySQL 1406, "Data too long" — which fails whatever
    wrote it. SQLite never enforces a VARCHAR length, so only this check sees it before MySQL
    does. Each entry names the column and both widths.
    """
    found: list[str] = []
    for column in table.columns:
        want = getattr(column.type, "length", None)
        have = getattr(live.get(column.name, {}).get("type"), "length", None)
        if isinstance(want, int) and isinstance(have, int) and have < want:
            found.append(f"{column.name} (VARCHAR({have}), needs {want})")
    return found


async def schema_drift(*, force: bool = False) -> dict[str, list[str]]:
    """Columns the code writes that the database does not have, by table.

    `create_all` creates a table that is missing and never alters one that is there, so a
    revision that adds a column leaves a deployment which has not run it with a schema the
    code writes against and the server rejects. What that looks like is one
    `OperationalError: Unknown column` per request and per batch of samples — thousands of
    lines of traceback, every measurement in those tables lost, and nothing anywhere saying
    that a migration is outstanding.

    Reported rather than repaired: Alembic owns the schema, the revision already exists, and
    applying DDL behind an operator's back is not something this project does. The answer is
    cached briefly so running the migration clears the report without a restart.
    """
    global _schema_drift, _schema_checked_at
    import time

    if not force and (time.monotonic() - _schema_checked_at) < SCHEMA_CHECK_TTL_S:
        return _schema_drift
    try:
        async with engine().connect() as connection:
            _schema_drift = await connection.run_sync(_inspect_drift)
    except Exception as exc:
        # A database that will not answer is already reported by `healthcheck`; this must not
        # turn into a second, competing story about the same outage.
        logger.warning("the schema could not be compared: %s", describe_error(exc))
        _schema_drift = {}
    _schema_checked_at = time.monotonic()
    return _schema_drift


def describe_drift(drift: dict[str, list[str]]) -> str:
    """The drift as one sentence, naming every column so the report is actionable."""
    parts: list[str] = []
    for table, columns in sorted(drift.items()):
        # A narrow column carries its widths in parentheses; a missing one is a bare name.
        absent = [column for column in columns if "(" not in column]
        narrow = [column for column in columns if "(" in column]
        if absent:
            parts.append(f"{table} is missing {', '.join(absent)}")
        if narrow:
            parts.append(f"{table} is too narrow at {', '.join(narrow)}")
    return "; ".join(parts)


MIGRATION_COMMAND = (
    "run `make migrate`, or `cd backend && .venv/bin/python -m alembic upgrade head` "
    "(Windows: `deploy\\windows\\rba.cmd migrate`)"
)


async def healthcheck() -> dict[str, Any]:
    """Report reachability without revealing host, user, or database name."""
    try:
        async with engine().connect() as connection:
            await connection.execute(text("SELECT 1"))
        return {"ok": True, "engine": get_settings().db_engine, "schema_mode": schema_mode}
    except Exception as exc:
        return {
            "ok": False,
            "engine": get_settings().db_engine,
            "schema_mode": schema_mode,
            "error": describe_error(exc),
        }


async def dispose() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None
