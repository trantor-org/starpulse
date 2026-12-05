"""The named policies, every accepted write of one, and the states its Transition hooks name by id.

Additive: the release before this one reads none of the three tables.

Revision ID: 8c1f5a7d2e94
Revises: 4aec4004eced
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8c1f5a7d2e94"
down_revision: str | tuple[str, ...] | None = "4aec4004eced"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "policies",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(), nullable=False, unique=True),
        sa.Column("hash", sa.String()),
        if_not_exists=True,
    )
    op.create_table(
        "policy_writes",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("policy_id", sa.String(36), sa.ForeignKey("policies.id"), nullable=False),
        sa.Column("hash", sa.String(), nullable=False),
        sa.Column("document", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        if_not_exists=True,
    )
    op.create_index("ix_policy_writes_hash", "policy_writes", ["hash"], if_not_exists=True)
    op.create_table(
        "policy_states",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("policy_id", sa.String(36), sa.ForeignKey("policies.id"), nullable=False),
        sa.Column("binding", sa.String(), nullable=False),
        sa.Column("end", sa.String(), nullable=False),
        sa.Column("machine_state_id", sa.String(36), nullable=False),
        sa.UniqueConstraint("policy_id", "binding", "end", name="uq_policy_states_end"),
        if_not_exists=True,
    )


def downgrade() -> None:
    for table in ("policy_states", "policy_writes", "policies"):
        op.drop_table(table)
