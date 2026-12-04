"""Copy an old inbox database's rows into the store the inbox now lives in.

The old file is only read: it stays where it is, so a release that must roll back still finds its inbox."""

from pathlib import Path

from sqlalchemy import Table, create_engine, inspect, select, update
from sqlalchemy.engine import Engine

from starpulse.github.adapters.outbound.cursors import github_reconcile_state
from starpulse.github.adapters.outbound.inbox import INSERTS, github_inbox
from starpulse.github.adapters.outbound.queue import github_inbox_state, state

__all__ = ["carry_over"]

#: Rows in one transaction of the copy, so a large inbox is never held in memory whole.
_CHUNK = 500
#: Each table with the columns that identify a row in it, in the order the copy reads it.
_TABLES: tuple[tuple[Table, tuple[str, ...]], ...] = (
    (github_inbox, ("id",)),
    (github_inbox_state, ("delivery_id", "consumer")),
    (github_reconcile_state, ("name",)),
)
#: The columns an old file has none of: the store gives each row its own.
_MINTED = ("id", "seq", "github_inbox_id")


def carry_over(engine: Engine, source: Path) -> dict[str, int]:
    """Insert the rows of the inbox database at `source` that `engine`'s store lacks, and count the rows each table
    gained. A row the store holds is left as it is; a table `source` lacks, or no file, copies nothing."""
    if not source.is_file():
        return {}
    old = create_engine(f"sqlite:///{source}")
    gained: dict[str, int] = {}
    try:
        held = set(inspect(old).get_table_names())
        insert = INSERTS[engine.dialect.name]
        for table, key in _TABLES:
            if table.name not in held:
                continue
            gained[table.name] = 0
            columns = [c for c in table.columns if c.name not in _MINTED]
            with old.connect() as reading:
                rows = reading.execute(select(*columns).order_by(*(table.c[k] for k in key))).mappings()
                while chunk := rows.fetchmany(_CHUNK):
                    with engine.begin() as db:
                        result = db.execute(insert(table).on_conflict_do_nothing(), [dict(row) for row in chunk])
                    gained[table.name] += result.rowcount
    finally:
        old.dispose()
    if github_inbox_state.name in gained:  # not only on a gain: an interrupted run left its rows unnamed
        named = select(github_inbox.c.id).where(github_inbox.c.delivery_id == state.delivery_id).scalar_subquery()
        with engine.begin() as db:
            db.execute(update(github_inbox_state).where(state.github_inbox_id.is_(None)).values(github_inbox_id=named))
    return gained
