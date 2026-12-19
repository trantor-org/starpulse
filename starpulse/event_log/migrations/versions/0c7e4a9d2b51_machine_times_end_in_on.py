"""Machine, policy, machine event, session, scheduler and adapter times move into their `_on` columns.

Each table is rebuilt from its own DDL with the new columns, their values copied, and its indexes made again over them.
The old columns stay until a later release drops them, nullable, since this release writes none. A downgrade copies the
new columns into the old ones and takes the new ones out.

Revision ID: 0c7e4a9d2b51
Revises: b6f1a9d3c7e2
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0c7e4a9d2b51"
down_revision: str | tuple[str, ...] | None = "b6f1a9d3c7e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: Per table, its time's stem and its new column's definition.
_TIMES = {
    "adapter_config": ("updated", "DATETIME NOT NULL"),
    "machine_active": ("activated", "DATETIME NOT NULL"),
    "machine_events": ("occurred", "DATETIME NOT NULL"),
    "machine_versions": ("created", "DATETIME NOT NULL"),
    "policy_versions": ("created", "DATETIME NOT NULL"),
    "scheduler_settings": ("enabled", "DATETIME"),
    "session_tasks": ("dispatched", "DATETIME"),
}


def _rebuild(table: str, ddl: str, source: dict[str, str], was: str, now: str) -> None:
    """Replace `table` with one of `ddl`, each column read from `source`'s column, else from itself."""
    db = op.get_bind()
    indexes = db.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE tbl_name = :t AND type = 'index' AND sql IS NOT NULL"),
        {"t": table},
    ).scalars()
    stem = _TIMES[table][0]
    kept = [re.sub(rf"\b{stem}_{was}\b", f"{stem}_{now}", sql) for sql in indexes]
    ddl, named = re.subn(rf'^CREATE TABLE "?{table}"?', f'CREATE TABLE "{table}__rebuilt"', ddl)
    assert named == 1, f"{table} has no CREATE TABLE of its own name"
    op.execute(sa.text(ddl))
    columns = [row[1] for row in db.execute(sa.text(f'PRAGMA table_info("{table}__rebuilt")'))]
    into = ", ".join(f'"{name}"' for name in columns)
    picked = ", ".join(f'"{source.get(name, name)}"' for name in columns)
    op.execute(sa.text(f'INSERT INTO "{table}__rebuilt" ({into}) SELECT {picked} FROM "{table}"'))  # noqa: S608
    op.execute(sa.text(f'DROP TABLE "{table}"'))
    op.execute(sa.text(f'ALTER TABLE "{table}__rebuilt" RENAME TO "{table}"'))
    for sql in kept:
        op.execute(sa.text(sql))


def _ddl(table: str) -> str:
    stored = sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t")
    return op.get_bind().execute(stored, {"t": table}).scalar_one()


def upgrade() -> None:
    for table, (stem, definition) in _TIMES.items():
        # the old column has no default, so a write naming only the new one would fail while it refused NULL
        ddl = re.sub(rf"\b({stem}_at DATETIME) NOT NULL", r"\1", _ddl(table))
        # beside the old column, not last: a column after the long texts is read through their overflow pages
        ddl, found = re.subn(rf"\b{stem}_at DATETIME\b", rf"{stem}_on {definition}, \g<0>", ddl)
        assert found == 1, f"{table}.{stem}_at is not declared once"
        _rebuild(table, ddl, {f"{stem}_on": f"{stem}_at"}, "at", "on")


def downgrade() -> None:
    for table, (stem, definition) in _TIMES.items():
        ddl = _ddl(table).replace(f"{stem}_on {definition}, ", "")
        if "NOT NULL" in definition:
            ddl = re.sub(rf"\b({stem}_at DATETIME)(?! NOT NULL)", r"\1 NOT NULL", ddl)
        _rebuild(table, ddl, {f"{stem}_at": f"{stem}_on"}, "on", "at")
