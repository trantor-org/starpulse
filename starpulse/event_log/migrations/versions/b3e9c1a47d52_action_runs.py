"""Keep one row per action a policy binding ran.

Additive: a release before this one reads and writes none of it.

Revision ID: b3e9c1a47d52
Revises: d5e8a3b71f04
"""

import sqlalchemy as sa
from alembic import op

revision: str = "b3e9c1a47d52"
down_revision: str | tuple[str, ...] | None = "d5e8a3b71f04"
branch_labels = None
depends_on = None


def upgrade() -> None:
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


def downgrade() -> None:
    """The table is additive, so a downgrade keeps it."""
