"""The `github_reconcile_state` table and the `SqlCursors` that keep the reconcile pass's cursors and ETags in it."""

import uuid
from dataclasses import dataclass

from sqlalchemy import Column, String, Table, select
from sqlalchemy.engine import Engine

from starpulse.github.adapters.outbound.inbox import INSERTS, metadata

__all__ = ["Cursor", "SqlCursors", "github_reconcile_state"]

github_reconcile_state = Table(
    "github_reconcile_state",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("name", String, nullable=False, unique=True),
    Column("cursor", String, nullable=False),
    Column("etag", String, nullable=True),
)


@dataclass(frozen=True)
class Cursor:
    """How far a read has got: an ISO timestamp, and the ETag of the first page that read it."""

    value: str
    etag: str | None = None


class SqlCursors:
    """One `Cursor` for each name: `deliveries`, `redelivery` (the start of the last finished start-up redelivery pass), and `pull-rows:<repository>` for each repository."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._insert = INSERTS[engine.dialect.name]

    def get(self, name: str) -> Cursor | None:
        with self._engine.connect() as db:
            row = db.execute(select(github_reconcile_state).where(github_reconcile_state.c.name == name)).one_or_none()
        return None if row is None else Cursor(row.cursor, row.etag)

    def put(self, name: str, cursor: Cursor) -> None:
        values = {"cursor": cursor.value, "etag": cursor.etag}
        statement = self._insert(github_reconcile_state).values(name=name, **values)
        with self._engine.begin() as db:
            db.execute(statement.on_conflict_do_update(index_elements=["name"], set_=values))
