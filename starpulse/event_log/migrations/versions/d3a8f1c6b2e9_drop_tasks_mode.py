"""Drop `tasks.mode` and `ck_tasks_mode`: a task no longer says whether a person attends it.

`tasks` is made again without the column or its check, every other row, column and index kept. The release before this
one still declares the column, so the drop is marked: a rollback runs `downgrade`, which makes `tasks` again with the
column, empty, and its check. The event log keeps every `mode` an Event carried, which no fold reads.

Revision ID: d3a8f1c6b2e9
Revises: c7e2a9f4b1d8
"""

import re
from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d3a8f1c6b2e9"
down_revision: str | tuple[str, ...] | None = "c7e2a9f4b1d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_COLUMN = re.compile(r"(?<=[,\s])mode VARCHAR(?:,[ \t]*)?")
_CHECK = re.compile(r",\s*CONSTRAINT ck_tasks_mode CHECK \(mode IN \('attended', 'unattended'\)\)")
_CONSTRAINTS = re.compile(r",\s*PRIMARY KEY")
_ADDED = "mode VARCHAR"
_ADDED_CHECK = "CONSTRAINT ck_tasks_mode CHECK (mode IN ('attended', 'unattended'))"


def _rebuild(ddl_of: Callable[[str], str]) -> None:
    """Replace `tasks` with a table of the DDL `ddl_of` makes of its own, every column but `mode` copied across."""
    bind = op.get_bind()
    ddl = bind.execute(sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tasks'")).scalar_one()
    columns = ", ".join(f'"{row[1]}"' for row in bind.execute(sa.text("PRAGMA table_info(tasks)")) if row[1] != "mode")
    kept = [
        sql
        for (sql,) in bind.execute(
            sa.text(
                "SELECT sql FROM sqlite_master WHERE tbl_name = 'tasks' AND type IN ('index', 'trigger') AND sql IS NOT NULL"
            )
        )
    ]
    op.execute(sa.text(re.sub(r'^CREATE TABLE "?tasks"?', 'CREATE TABLE "tasks__rebuilt"', ddl_of(ddl), count=1)))
    op.execute(sa.text(f'INSERT INTO "tasks__rebuilt" ({columns}) SELECT {columns} FROM tasks'))
    op.execute(sa.text("DROP TABLE tasks"))
    op.execute(sa.text('ALTER TABLE "tasks__rebuilt" RENAME TO tasks'))
    for sql in kept:
        op.execute(sa.text(sql))


def _without(ddl: str) -> str:
    ddl, cut = _COLUMN.subn("", ddl, count=1)
    assert cut == 1, "tasks is not declared as this revision expects"
    return re.sub(r",\s*\)\s*$", "\n)", _CHECK.sub("", ddl, count=1))


def _with(ddl: str) -> str:
    assert not _COLUMN.search(ddl), "tasks is not declared as this revision expects"
    ddl, cut = _CONSTRAINTS.subn(f", {_ADDED}, \n\tPRIMARY KEY", ddl, count=1)
    assert cut == 1, "tasks is not declared as this revision expects"
    return ddl.rstrip()[:-1].rstrip() + f", \n\t{_ADDED_CHECK}\n)"


def upgrade() -> None:
    _rebuild(_without)


def downgrade() -> None:
    _rebuild(_with)
