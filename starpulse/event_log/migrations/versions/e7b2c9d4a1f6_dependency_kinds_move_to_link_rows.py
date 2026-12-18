"""Move each dependency's kind and source onto its `task_dependencies` row and drop `tasks.dependency_kinds`.

A mark whose row an archive removed is not carried: its park stays in the task's comments. The release before this one
declares the column, so the drop is marked: a rollback runs `downgrade`, which writes the marks back from the rows.

Revision ID: e7b2c9d4a1f6
Revises: a2c6e9f4b8d3
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7b2c9d4a1f6"
down_revision: str | tuple[str, ...] | None = "a2c6e9f4b8d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: The mark a task's `dependency_kinds` holds for the task a link row waits on.
_MARK = (
    "FROM tasks AS t JOIN json_each(t.dependency_kinds) AS mark JOIN tasks AS target ON lower(target.key) = lower(mark.key)"
    " WHERE t.id = task_dependencies.task_id AND target.id = task_dependencies.depends_on_task_id"
)
_MARKED = "FROM task_dependencies AS d WHERE d.task_id = tasks.id AND d.kind != 'task'"


def upgrade() -> None:
    op.add_column("task_dependencies", sa.Column("kind", sa.String(), nullable=False, server_default="task"))
    op.add_column("task_dependencies", sa.Column("source", sa.String(), nullable=True))
    op.execute(
        "UPDATE task_dependencies SET (kind, source) ="
        f" (SELECT mark.value ->> '$.kind', mark.value ->> '$.source' {_MARK}) WHERE EXISTS (SELECT 1 {_MARK})"
    )
    op.drop_column("tasks", "dependency_kinds")


def downgrade() -> None:
    op.add_column("tasks", sa.Column("dependency_kinds", sa.JSON(), nullable=False, server_default="{}"))
    op.execute(
        "UPDATE tasks SET dependency_kinds = (SELECT json_group_object(target.key,"
        " json_object('kind', d.kind, 'source', d.source)) FROM task_dependencies AS d JOIN tasks AS target"
        " ON target.id = d.depends_on_task_id WHERE d.task_id = tasks.id AND d.kind != 'task')"
        f" WHERE EXISTS (SELECT 1 {_MARKED})"
    )
    op.drop_column("task_dependencies", "source")
    op.drop_column("task_dependencies", "kind")
