"""`python -m app.cli create-database`: what install.sh runs before the migrations.

It creates DB_NAME when absent and nothing else, and refuses a database the migrations did not
build — another application's, or one the backend filled with `create_all` before Alembic ran
(the STG first install: `Unknown database`, then `Table 'bulk_items' already exists`).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app import cli
from app.config import get_settings
from app.db import session as db_session


@pytest.fixture
def mysql_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Settings that say MySQL; the database StreamLens opens is a SQLite file standing in."""
    settings = get_settings()
    monkeypatch.setattr(settings, "db_engine", "mysql")
    monkeypatch.setattr(settings, "db_name", "rba")
    monkeypatch.setattr(settings, "db_user", "rba_user")
    file = tmp_path / "rba.sqlite"
    sqlite3.connect(file).close()

    def opened(url: str, **kwargs: Any) -> Any:
        return create_async_engine(f"sqlite+aiosqlite:///{file}")

    monkeypatch.setattr(db_session, "create_async_engine", opened)
    return file


def _tables(file: Path, *names: str) -> None:
    with sqlite3.connect(file) as connection:
        for name in names:
            connection.execute(f"CREATE TABLE {name} (id INTEGER PRIMARY KEY)")


def _created(monkeypatch: pytest.MonkeyPatch, value: bool) -> None:
    async def create() -> bool:
        return value

    monkeypatch.setattr(db_session, "_create_database", create)


async def test_a_database_it_creates_is_ready(
    mysql_named: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _created(monkeypatch, True)
    check = await db_session.prepare_database()
    assert check.ok and check.created
    assert check.message == "Database `rba` created, empty."


async def test_an_existing_empty_database_and_one_under_migrations_are_ready(
    mysql_named: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _created(monkeypatch, False)
    assert (await db_session.prepare_database()).ok
    _tables(mysql_named, "alembic_version", "jobs")
    check = await db_session.prepare_database()
    assert check.ok and not check.created
    assert "under migrations" in check.message


async def test_tables_without_alembic_version_are_refused_and_named(
    mysql_named: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The STG state: the backend's create_all ran before the migrations ever did."""
    _created(monkeypatch, False)
    _tables(mysql_named, "bulk_items", "jobs", "settings")
    check = await db_session.prepare_database()
    assert not check.ok
    assert check.tables == ["bulk_items", "jobs", "settings"]
    assert "bulk_items, jobs, settings" in check.message
    assert "no `alembic_version`" in check.message
    assert "alembic stamp head" in check.message
    assert "Nothing was changed" in check.message


async def test_an_account_that_may_not_create_it_gets_the_sql_for_the_dba(
    mysql_named: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused() -> bool:
        raise PermissionError("(1044, \"Access denied for user 'rba_user'@'%' to database 'rba'\")")

    monkeypatch.setattr(db_session, "_create_database", refused)
    check = await db_session.prepare_database()
    assert not check.ok
    assert "Access denied" in check.message
    assert (
        "CREATE DATABASE IF NOT EXISTS `rba` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
        in check.message
    )
    assert "GRANT ALL PRIVILEGES ON `rba`.* TO 'rba_user'@'%';" in check.message


async def test_only_db_name_is_ever_created(monkeypatch: pytest.MonkeyPatch) -> None:
    """The one server-level statement names DB_NAME and nothing else; nothing is dropped."""
    settings = get_settings()
    monkeypatch.setattr(settings, "db_engine", "mysql")
    monkeypatch.setattr(settings, "db_name", "streamlens_stg")
    sent: list[tuple[str, dict[str, Any] | None]] = []

    class Result:
        def first(self) -> None:
            return None  # the database is absent

    class Connection:
        async def __aenter__(self) -> Connection:
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Result:
            sent.append((str(statement), params))
            return Result()

    class Engine:
        def connect(self) -> Connection:
            return Connection()

        async def dispose(self) -> None:
            return None

    monkeypatch.setattr(db_session, "create_async_engine", lambda url, **kwargs: Engine())
    assert await db_session._create_database() is True
    assert sent[0][1] == {"name": "streamlens_stg"}
    assert sent[1][0] == (
        "CREATE DATABASE IF NOT EXISTS `streamlens_stg` "
        "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
    )
    assert len(sent) == 2
    assert not any("DROP" in statement.upper() for statement, _ in sent)


def test_the_command_exits_non_zero_when_the_database_is_not_ready(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def refused() -> db_session.DatabaseCheck:
        return db_session.DatabaseCheck(ok=False, message="not ready: reason")

    monkeypatch.setattr(db_session, "prepare_database", refused)
    assert cli.main(["create-database"]) == 1
    assert "not ready: reason" in capsys.readouterr().err


def test_sqlite_needs_nothing_created(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "db_engine", "sqlite")
    assert cli.main(["create-database"]) == 0
