"""Delete the rows of every table that holds a task's id whose task has no row in `tasks`.

The keys `b3d6f1a8c492` declared left those rows in place for the release before it; that release has merged, so
`PRAGMA foreign_key_check` is empty here. A store with no task row at all keeps its rows, which a rebuild of the read
model still fills. Downgrade restores nothing: the rows named no task.

Revision ID: c7a41e9d2b58
Revises: b3d6f1a8c492
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c7a41e9d2b58"
down_revision: str | tuple[str, ...] | None = "b3d6f1a8c492"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Each table that holds a task's id, with its column.
_HOLDERS = (
    ("stays", "task_id"),
    ("point_spend", "task_id"),
    ("traces", "task_id"),
    ("scheduler_runs", "task_id"),
    ("task_links", "task_id"),
    ("lane_changes", "task_uuid"),
    ("trajectory_points", None),
    ("trajectory_tasks", "task_uuid"),
)


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT 1 FROM tasks LIMIT 1").first() is None:
        return  # a store whose task rows a rebuild fills after the migration: every row looks orphaned until then
    for table, column in _HOLDERS:
        if column:
            op.execute(f"DELETE FROM {table} WHERE {column} NOT IN (SELECT id FROM tasks)")
        else:  # the points go before the trajectory rows whose code names them
            op.execute(
                f"DELETE FROM {table} WHERE task IN"
                " (SELECT code FROM trajectory_tasks WHERE task_uuid NOT IN (SELECT id FROM tasks))"
            )


def downgrade() -> None:
    pass
