"""A task's `kind` column holds `docs`, the kind of a doc-only task, which runs no build phase.

`tasks` is made again with `ck_tasks_kind` allowing `docs`, every row and index kept. A downgrade reads a docs task as
`execute`, the kind it ran under before.

Revision ID: e4b7c1d9a2f6
Revises: e4b8d2f6a1c7
"""

import re
from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Connection

revision: str = "e4b7c1d9a2f6"
down_revision: str | tuple[str, ...] | None = "e4b8d2f6a1c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KINDS = "'mechanical', 'execute', 'diagnose', 'decide', 'spike', 'one-off'"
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
    _rebuild(op.get_bind(), _swap(_KINDS, f"{_KINDS}, 'docs'"))


def downgrade() -> None:
    bind = op.get_bind()
    op.execute(sa.text("UPDATE tasks SET kind = 'execute' WHERE kind = 'docs'"))
    _rebuild(bind, _swap(f"{_KINDS}, 'docs'", _KINDS))
