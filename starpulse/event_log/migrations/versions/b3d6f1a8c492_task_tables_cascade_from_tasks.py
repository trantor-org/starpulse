"""Every table that holds a task's id declares a foreign key to `tasks.id` with `ON DELETE CASCADE`.

A row whose task is gone keeps its place here: the release before this one still reads these tables, so a later release
deletes those rows. The keys are deferred, so a row that names no task fails only when something writes it. Downgrade
drops the keys.

Revision ID: b3d6f1a8c492
Revises: b3d7f1a5c902
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b3d6f1a8c492"
down_revision: str | tuple[str, ...] | None = "b3d7f1a5c902"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Each table the metadata declares that holds a task's id, with its column.
_DECLARED = (
    ("stays", "task_id"),
    ("point_spend", "task_id"),
    ("traces", "task_id"),
    ("scheduler_runs", "task_id"),
    ("task_links", "task_id"),
    ("lane_changes", "task_uuid"),
    ("trajectory_tasks", "task_uuid"),
)


def upgrade() -> None:
    for table, column in _DECLARED:
        with op.batch_alter_table(table, recreate="always") as batch:
            batch.create_foreign_key(
                f"fk_{table}_{column}_tasks",
                "tasks",
                [column],
                ["id"],
                ondelete="CASCADE",
                deferrable=True,
                initially="DEFERRED",
            )
    with op.batch_alter_table(
        "trajectory_points", recreate="always", table_kwargs={"sqlite_with_rowid": False}
    ) as batch:
        batch.create_foreign_key(
            "fk_trajectory_points_task_trajectory_tasks",
            "trajectory_tasks",
            ["task"],
            ["code"],
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        )


def downgrade() -> None:
    with op.batch_alter_table(
        "trajectory_points", recreate="always", table_kwargs={"sqlite_with_rowid": False}
    ) as batch:
        batch.drop_constraint("fk_trajectory_points_task_trajectory_tasks", type_="foreignkey")
    for table, column in _DECLARED:
        with op.batch_alter_table(table, recreate="always") as batch:
            batch.drop_constraint(f"fk_{table}_{column}_tasks", type_="foreignkey")
