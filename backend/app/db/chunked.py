"""Delete many rows without one long transaction.

A run that aged for a day leaves millions of sample rows. Deleting them in one statement holds
row locks and undo for as long as it takes, fills the binary log at once, and keeps a pooled
connection busy past `RBA_DB_POOL_TIMEOUT_S`, so every other request waits or fails behind it.
Here each chunk is its own short transaction: a page of primary keys is read, those rows are
deleted, the connection goes back to the pool, and the loop yields before the next page.
"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import delete, select

from app.db import session as db_session

CHUNK_ROWS = 5000
# A breath between chunks, so a large purge shares the database with live work.
PAUSE_S = 0.02


async def delete_in_chunks(
    model: Any, *conditions: Any, chunk: int = CHUNK_ROWS, pause_s: float = PAUSE_S
) -> int:
    """Delete every row of `model` matching `conditions`, a chunk per transaction.

    Returns how many rows went. The model's single-column primary key pages the work.
    """
    key = model.__mapper__.primary_key[0]
    removed = 0
    while True:
        async with db_session.session_scope() as session:
            ids = list(
                (await session.execute(select(key).where(*conditions).limit(chunk))).scalars()
            )
            if not ids:
                return removed
            await session.execute(
                delete(model).where(key.in_(ids)).execution_options(synchronize_session=False)
            )
        removed += len(ids)
        if len(ids) < chunk:
            return removed
        await asyncio.sleep(pause_s)
