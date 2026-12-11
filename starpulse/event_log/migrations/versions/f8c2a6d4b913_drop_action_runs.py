"""Drop the `action_runs` table the policy actions counter replaced.

The release before this one neither reads nor writes it, and classes it dead. Downgrade recreates it empty.

Revision ID: f8c2a6d4b913
Revises: c5e1a7d39b24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f8c2a6d4b913"
down_revision: str | tuple[str, ...] | None = "c5e1a7d39b24"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("action_runs", if_exists=True)


def downgrade() -> None:
    op.create_table(
        "action_runs",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("policy", sa.String(), nullable=False),
        sa.Column("policy_version", sa.String(), nullable=False),
        sa.Column("binding", sa.String(), nullable=False),
        sa.Column("task", sa.String(), nullable=False),
        sa.Column("hook", sa.JSON(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("result", sa.String(), nullable=False),
        sa.Column("reason", sa.String()),
        sa.Column("at", sa.Float(), nullable=False),
        sa.UniqueConstraint("source", "policy", "binding", name="uq_action_runs_raise"),
        if_not_exists=True,
    )
    op.create_index("ix_action_runs_task", "action_runs", ["task", "at"], if_not_exists=True)
