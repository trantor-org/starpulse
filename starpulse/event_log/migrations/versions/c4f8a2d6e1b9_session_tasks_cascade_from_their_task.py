"""`session_tasks.task_id` is a cascading key to `tasks`, so deleting a task deletes the sessions bound to it.

Rows are copied as they are with foreign keys off, so a row naming a task no row holds stays, as the orphans of the other
task tables did. A rollback keeps the key, which the release before ignores.

Revision ID: c4f8a2d6e1b9
Revises: c5a8d2f9b4e1
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c4f8a2d6e1b9"
down_revision: str | tuple[str, ...] | None = "c5a8d2f9b4e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("session_tasks") as batch:
        batch.create_foreign_key(
            "fk_session_tasks_task_id_tasks",
            "tasks",
            ["task_id"],
            ["id"],
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        )


def downgrade() -> None:
    """Leave the key: the release before ignores it, and dropping one needs the release that stopped using it."""
