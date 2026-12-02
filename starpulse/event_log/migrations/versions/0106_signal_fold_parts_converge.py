"""Create the signal fold parts table on a store the renumber skipped it on.

A store that recorded 0102 for the drop migration before the renumber never ran `0102_signal_fold_parts`, so it holds
no table and every session fold fails. A store that has the table keeps it.

Revision ID: 0106
Revises: 0105
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0106"
down_revision: str | tuple[str, ...] | None = "0105"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "starpulse_signal_fold_parts",
        sa.Column("view", sa.String(), nullable=False),
        sa.Column("harness", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.Column("part", sa.Integer(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("view", "harness", "session", "part"),
        if_not_exists=True,
    )


def downgrade() -> None:
    raise NotImplementedError("the table is additive, not dropped")
