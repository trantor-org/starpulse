"""Cover the read of a window's peers, so a task's spend opens none of their phase rows.

Both reads took their columns from the table, each row with its stored phase row beside them. The covering index serves
the window read the `last_at` index served, so that one is dropped.

Revision ID: 0d12b4b14b75
Revises: 9431fca65254
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0d12b4b14b75"
down_revision: str | tuple[str, ...] | None = "9431fca65254"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "starpulse_task_phase_spend"


def upgrade() -> None:
    op.create_index(
        "ix_starpulse_task_phase_spend_peers",
        _TABLE,
        ["task", "last_at", "phase", "profile", "wte"],
        if_not_exists=True,
    )
    op.drop_index("ix_starpulse_task_phase_spend_last_at", _TABLE, if_exists=True)


def downgrade() -> None:
    op.create_index("ix_starpulse_task_phase_spend_last_at", _TABLE, ["last_at"], if_not_exists=True)
    op.drop_index("ix_starpulse_task_phase_spend_peers", _TABLE)
