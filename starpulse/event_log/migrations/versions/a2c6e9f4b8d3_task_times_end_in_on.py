"""Task and machine task times move into `created_on`, `updated_on`, `entered_on`, `archived_on` and `active_on`.

Each table is rebuilt from its own DDL with the new columns, their values copied, and its indexes made again over them.
The old columns stay until a later release drops them, nullable where they had no default, since this release writes
none. A downgrade copies the new columns into the old ones and takes the new ones out.

Revision ID: a2c6e9f4b8d3
Revises: f1b6d9a3c7e4
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a2c6e9f4b8d3"
down_revision: str | tuple[str, ...] | None = "f1b6d9a3c7e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: Per table, each time's stem with its new column's definition.
_TIMES = {
    "tasks": {
        "created": "DATETIME NOT NULL",
        "updated": "DATETIME NOT NULL",
        "entered": "DATETIME DEFAULT '1970-01-01 00:00:00.000000' NOT NULL",
        "archived": "DATETIME",
    },
    "machine_tasks": {"active": "DATETIME NOT NULL"},
}
#: The old columns with no default, which a write naming only the new ones would fail while they refused NULL.
_REQUIRED = ("created_at", "updated_at", "active_at")


def _renamed(sql: str, was: str, now: str) -> str:
    """`sql` of an index with each time column, and an index named for one, spelled `now` in place of `was`."""
    stems = "|".join(stem for columns in _TIMES.values() for stem in columns)
    return re.sub(rf"(\b|(?<=ix_tasks_))({stems})_{was}\b", rf"\2_{now}", sql)


def _rebuild(table: str, ddl: str, source: dict[str, str], was: str, now: str) -> None:
    """Replace `table` with one of `ddl`, each column read from `source`'s column, else from itself."""
    db = op.get_bind()
    indexes = db.execute(
        sa.text(
            "SELECT sql FROM sqlite_master WHERE tbl_name = :t AND type IN ('index', 'trigger') AND sql IS NOT NULL"
        ),
        {"t": table},
    ).scalars()
    kept = [_renamed(sql, was, now) for sql in indexes]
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
        ddl = _ddl(table)
        for column in _REQUIRED:
            ddl = re.sub(rf"\b({column} DATETIME) NOT NULL", r"\1", ddl)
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
        for column in _REQUIRED:
            ddl = re.sub(rf"\b({column} DATETIME)(?! NOT NULL)", r"\1 NOT NULL", ddl)
        _rebuild(table, ddl, {f"{stem}_at": f"{stem}_on" for stem in times}, "on", "at")
