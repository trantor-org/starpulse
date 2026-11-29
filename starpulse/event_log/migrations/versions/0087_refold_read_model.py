"""Refold the read model from the Task streams revision 0085 rewrote.

0085 emptied the read model's Task tables but kept the projectors' checkpoints, so each fold resumed past every Event
the tables had held and folded only the `TaskKeyed` Event 0085 appended: each Task stored before it became a row with no
state, which no lane draws, and the search index took the blank row. This revision empties the read model's tables again
and drops the three checkpoints, so the projectors fold every Task Event and machine event from the start and the search
index takes each refolded row.

Revision ID: 0087
Revises: 0086
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0087"
down_revision: str | tuple[str, ...] | None = "0086"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("starpulse_task_criteria", "starpulse_tasks", "starpulse_board_keys", "starpulse_machine_tasks")


def upgrade() -> None:
    bind = op.get_bind()
    for table in _TABLES:
        bind.exec_driver_sql(f"DELETE FROM {table}")
    bind.exec_driver_sql(
        "DELETE FROM starpulse_checkpoints WHERE name IN ('read-model:tasks', 'read-model:machine-tasks', 'read-model:search-comments')"
    )


def downgrade() -> None:
    """Nothing to restore: the projectors refold the tables from History."""
