"""Run and Run History times move into `started_on`, `finished_on` and `occurred_on`.

Each table is rebuilt from its own DDL with the new columns, their values copied, and its indexes made again over them.
The old columns stay until a later release drops them, nullable, since this release writes none. A downgrade copies the
new columns into the old ones and takes the new ones out.

Revision ID: d9f3b7a1c5e2
Revises: 0c7e4a9d2b51
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d9f3b7a1c5e2"
down_revision: str | tuple[str, ...] | None = "0c7e4a9d2b51"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: Per table, each time's stem with its new column's definition.
_TIMES = {
    "run_history": {"occurred": "DATETIME NOT NULL"},
    "runs": {"started": "DATETIME", "finished": "DATETIME"},
}


def _rebuild(table: str, ddl: str, source: dict[str, str], was: str, now: str) -> None:
    """Replace `table` with one of `ddl`, each column read from `source`'s column, else from itself."""
    db = op.get_bind()
    indexes = db.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE tbl_name = :t AND type = 'index' AND sql IS NOT NULL"),
        {"t": table},
    ).scalars()
    stems = "|".join(_TIMES[table])
    kept = [re.sub(rf"\b({stems})_{was}\b", rf"\1_{now}", sql) for sql in indexes]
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
    for table, times in _TIMES.items():
        # the old column has no default, so a write naming only the new one would fail while it refused NULL
        ddl = re.sub(r"\b(occurred_at DATETIME) NOT NULL", r"\1", _ddl(table))
        for stem, definition in times.items():
            # beside the old column, not last: a column after the long texts is read through their overflow pages
            ddl, found = re.subn(rf"\b{stem}_at DATETIME\b", rf"{stem}_on {definition}, \g<0>", ddl)
            assert found == 1, f"{table}.{stem}_at is not declared once"
        _rebuild(table, ddl, {f"{stem}_on": f"{stem}_at" for stem in times}, "at", "on")


def downgrade() -> None:
    for table, times in _TIMES.items():
        ddl = _ddl(table)
        for stem, definition in times.items():
            ddl = ddl.replace(f"{stem}_on {definition}, ", "")
        ddl = re.sub(r"\b(occurred_at DATETIME)(?! NOT NULL)", r"\1 NOT NULL", ddl)
        _rebuild(table, ddl, {f"{stem}_at": f"{stem}_on" for stem in times}, "on", "at")
