"""Index `machine_tasks` by machine and state, holding what a count of its rows by both reads.

Revision ID: a7c3e9f1b5d2
Revises: d7b1e4f9a2c6
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a7c3e9f1b5d2"
down_revision: str | tuple[str, ...] | None = "d7b1e4f9a2c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_machine_tasks_machine_state", "machine_tasks", ["machine_id", "state_id", "active_on", "task_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_machine_tasks_machine_state", table_name="machine_tasks")
