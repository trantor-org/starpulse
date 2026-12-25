"""A task's `kind` column holds `retro`, the kind of a task that ships nothing and runs `start` alone.

`tasks` is made again with `ck_tasks_kind` allowing it, every row and index kept, and each open retro task moves from
`execute` to it; a finished one keeps the kind it ran under. It is marked because the release before cannot read a
`retro` task: a rollback's downgrade reads each one as `execute` again.

Revision ID: e5a2c8f4b1d9
Revises: c1d7e4a9f2b8
"""

import re
from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Connection

revision: str = "e5a2c8f4b1d9"
down_revision: str | tuple[str, ...] | None = "c1d7e4a9f2b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_KINDS = "'mechanical', 'execute', 'diagnose', 'decide', 'spike', 'one-off', 'docs'"
_CHECK = "CONSTRAINT ck_tasks_kind CHECK (kind IN ({}))"


def _rebuild(bind: Connection, ddl_of: Callable[[str], str]) -> None:
    """Replace `tasks` with a table of the DDL `ddl_of` makes of its own, every row copied and its indexes made again."""
    ddl = bind.execute(sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tasks'")).scalar_one()
    kept = [
        sql
        for (sql,) in bind.execute(
            sa.text(
                "SELECT sql FROM sqlite_master WHERE tbl_name = 'tasks' AND type IN ('index', 'trigger') AND sql IS NOT NULL"
            )
        )
    ]
    op.execute(sa.text(re.sub(r'^CREATE TABLE "?tasks"?', 'CREATE TABLE "tasks__rebuilt"', ddl_of(ddl), count=1)))
    op.execute(sa.text('INSERT INTO "tasks__rebuilt" SELECT * FROM tasks'))
    op.execute(sa.text("DROP TABLE tasks"))
    op.execute(sa.text('ALTER TABLE "tasks__rebuilt" RENAME TO tasks'))
    for sql in kept:
        op.execute(sa.text(sql))


def _swap(old: str, new: str) -> Callable[[str], str]:
    def ddl(sql: str) -> str:
        assert sql.count(_CHECK.format(old)) == 1, "tasks is not declared as this revision expects"
        return sql.replace(_CHECK.format(old), _CHECK.format(new))

    return ddl


def upgrade() -> None:
    _rebuild(op.get_bind(), _swap(_KINDS, f"{_KINDS}, 'retro'"))
    op.execute(
        sa.text(
            "UPDATE tasks SET kind = 'retro' WHERE type = 'retro' AND kind = 'execute'"
            " AND completed_on IS NULL AND archived_on IS NULL"
        )
    )


def downgrade() -> None:
    op.execute(sa.text("UPDATE tasks SET kind = 'execute' WHERE kind = 'retro'"))
    _rebuild(op.get_bind(), _swap(f"{_KINDS}, 'retro'", _KINDS))
