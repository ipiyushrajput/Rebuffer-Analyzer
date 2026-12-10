"""CASCADA viewership: a table per channel and week, and the batch item's viewership

`cascada_viewership_samples` caches one channel's viewing time for a week and the week before
it, measured by the realtime call (`target_metrics[]=view_time_in_sec`, one value a minute) or
the historical one (`"target_metrics": ["viewing_time"]`, one value a UTC day). It has a table
of its own for the reason errors do: `cascada_samples` is the rebuffering record.

`batch_items.viewership` holds what the batch report states about a selected channel's
audience: this week's and last week's average viewing time, how it moved, and whether last
week's rebuffering was already above the threshold.

Both are created only when absent, because `create_all` builds a fresh database from the
models before anyone runs a migration.

Revision ID: a3c9e5f17b42
Revises: f2b8d4a06c31
Create Date: 2026-12-10 09:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.config import get_settings

revision = "a3c9e5f17b42"
down_revision = "f2b8d4a06c31"
branch_labels = None
depends_on = None

VIEWERSHIP = get_settings().table_name("cascada_viewership_samples")
BATCH_ITEMS = get_settings().table_name("batch_items")
COLUMN = "viewership"
BULK_ITEMS = get_settings().table_name("bulk_items")


def _tables() -> set[str]:
    if op.get_context().as_sql:
        return set()
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    if op.get_context().as_sql:
        return set()
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if VIEWERSHIP not in _tables():
        op.create_table(
            VIEWERSHIP,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("service_id", sa.String(length=64), nullable=False),
            sa.Column("channel_name", sa.String(length=255), nullable=False),
            sa.Column("country", sa.String(length=8), nullable=True),
            sa.Column("source", sa.String(length=16), nullable=False, server_default="realtime"),
            sa.Column("window_from", sa.BigInteger(), nullable=False),
            sa.Column("window_to", sa.BigInteger(), nullable=False),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("average", sa.Float(), nullable=True),
            sa.Column("previous_average", sa.Float(), nullable=True),
            sa.Column("truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("series", sa.JSON(), nullable=True),
        )
        op.create_index(f"ix_{VIEWERSHIP}_service_id", VIEWERSHIP, ["service_id"])
        op.create_index(f"ix_{VIEWERSHIP}_country", VIEWERSHIP, ["country"])
        op.create_index(f"ix_{VIEWERSHIP}_fetched_at", VIEWERSHIP, ["fetched_at"])
        op.create_index(
            "ix_cascada_viewership_window",
            VIEWERSHIP,
            ["service_id", "source", "window_from", "window_to"],
            unique=True,
        )
    if COLUMN not in _columns(BATCH_ITEMS):
        op.add_column(BATCH_ITEMS, sa.Column(COLUMN, sa.JSON(), nullable=True))
    _undash()


def _undash() -> None:
    """Names StreamLens wrote with a dash, rewritten as it now writes them.

    The verdict names are stored on reports and bulk rows, and the names this tool gives its
    own runs (a bulk job, an automated batch, a replay) on jobs and reports. A channel's own
    name, as the catalogue publishes it, is never touched.
    """
    if op.get_context().as_sql:
        return
    settings = get_settings()
    verdicts = ("REBUFFERING — STREAM DEFECT", "REBUFFERING RISK — STREAM DEFECT")
    for table in (settings.table_name("reports"), BULK_ITEMS):
        if "verdict_status" not in _columns(table):
            continue
        for old in verdicts:
            op.execute(
                sa.text(f"UPDATE {table} SET verdict_status = :new WHERE verdict_status = :old")
                .bindparams(new=old.replace(" — ", ": "), old=old)
            )
    for table in (settings.table_name("jobs"), settings.table_name("reports")):
        if "channel_name" not in _columns(table):
            continue
        for old, new in (("Bulk — ", "Bulk: "), ("Automated batch — ", "Automated batch: ")):
            op.execute(
                sa.text(
                    f"UPDATE {table} SET channel_name = REPLACE(channel_name, :old, :new) "
                    "WHERE channel_name LIKE :prefix"
                ).bindparams(old=old, new=new, prefix=f"{old}%")
            )
        op.execute(
            sa.text(
                f"UPDATE {table} SET channel_name = REPLACE(channel_name, :old, :new) "
                "WHERE channel_name LIKE :suffix"
            ).bindparams(old=" — replay", new=" (replay)", suffix="% — replay")
        )


def downgrade() -> None:
    op.drop_column(BATCH_ITEMS, COLUMN)
    op.drop_index("ix_cascada_viewership_window", table_name=VIEWERSHIP)
    op.drop_index(f"ix_{VIEWERSHIP}_fetched_at", table_name=VIEWERSHIP)
    op.drop_index(f"ix_{VIEWERSHIP}_country", table_name=VIEWERSHIP)
    op.drop_index(f"ix_{VIEWERSHIP}_service_id", table_name=VIEWERSHIP)
    op.drop_table(VIEWERSHIP)
