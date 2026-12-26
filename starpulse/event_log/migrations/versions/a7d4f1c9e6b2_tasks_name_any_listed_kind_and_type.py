"""A task's `kind` and `type` columns hold any key of the owner's lists, which the Board's rules check.

`tasks` is made again without `ck_tasks_kind` and `ck_tasks_type`, every row and index kept. It is marked because the
release before reads no key its own sets lack: a downgrade reads such a kind as `execute` and such a type
as `chore`, then holds both columns to the old sets again.

Revision ID: a7d4f1c9e6b2
Revises: c4f7a92e1d3b
"""

import re
from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7d4f1c9e6b2"
down_revision: str | tuple[str, ...] | None = "c4f7a92e1d3b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: Each column with the values the release before holds it to, and the one any other value reads as there.
_HELD = {
    "kind": ("'mechanical', 'execute', 'diagnose', 'decide', 'spike', 'one-off', 'docs', 'retro'", "execute"),
    "type": ("'spike', 'story', 'bug', 'chore', 'incident', 'check', 'retro'", "chore"),
}


def _check(column: str) -> str:
    return f"CONSTRAINT ck_tasks_{column} CHECK ({column} IN ({_HELD[column][0]}))"


def _rebuild(ddl_of: Callable[[str], str]) -> None:
    """Replace `tasks` with a table of the DDL `ddl_of` makes of its own, every row copied and its indexes made again.

    Each trigger that names `tasks`, on whatever table, is dropped first and made again, since the rename reads them.
    """
    bind = op.get_bind()
    ddl = bind.execute(sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tasks'")).scalar_one()
    indexes = bind.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE tbl_name = 'tasks' AND type = 'index' AND sql IS NOT NULL")
    )
    kept = [sql for (sql,) in indexes]
    triggers = bind.execute(
        sa.text(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND (tbl_name = 'tasks' OR sql LIKE '%tasks%')"
        )
    ).all()
    for name, sql in triggers:
        op.execute(sa.text(f'DROP TRIGGER "{name}"'))
        kept.append(sql)
    op.execute(sa.text(re.sub(r'^CREATE TABLE "?tasks"?', 'CREATE TABLE "tasks__rebuilt"', ddl_of(ddl), count=1)))
    op.execute(sa.text('INSERT INTO "tasks__rebuilt" SELECT * FROM tasks'))
    op.execute(sa.text("DROP TABLE tasks"))
    op.execute(sa.text('ALTER TABLE "tasks__rebuilt" RENAME TO tasks'))
    for sql in kept:
        op.execute(sa.text(sql.replace(":", r"\:")))


def upgrade() -> None:
    def unheld(sql: str) -> str:
        for column in _HELD:
            sql, dropped = re.subn(r",\s*" + re.escape(_check(column)), "", sql)
            assert dropped == 1, "tasks is not declared as this revision expects"
        return sql

    _rebuild(unheld)


def downgrade() -> None:
    for column, (values, other) in _HELD.items():
        listed = f'SELECT "key" FROM task_{column}s'  # the only new values the upgraded release writes
        op.execute(
            sa.text(
                f"UPDATE tasks SET {column} = '{other}' WHERE {column} IN ({listed}) AND {column} NOT IN ({values})"
            )
        )
    checks = ", ".join(_check(column) for column in _HELD)
    _rebuild(lambda sql: f"{sql.rstrip().removesuffix(')').rstrip()}, {checks})")
