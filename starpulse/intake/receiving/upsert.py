"""The core's upsert: a redelivered row lands once, and with an `order` column an older version never overwrites a newer."""

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Connection, Table
from sqlalchemy.dialects import sqlite

__all__ = ["upsert"]


def upsert(
    conn: Connection, table: Table, row: Mapping[str, Any], keys: Sequence[str], *, order: str | None = None
) -> None:
    """Insert `row`, or update the row with the same `keys`. With `order` (a column that grows with the provider's
    version of the row), an update lands only when `row`'s is at least the stored one's."""
    insert = sqlite.insert(table).values(dict(row))
    changes = {name: insert.excluded[name] for name in row if name not in keys}
    guard = table.c[order] <= insert.excluded[order] if order else None
    conn.execute(insert.on_conflict_do_update(index_elements=list(keys), set_=changes, where=guard))
