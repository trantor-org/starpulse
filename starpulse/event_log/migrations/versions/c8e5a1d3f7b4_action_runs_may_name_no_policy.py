"""Let a run in `action_runs` name no policy, version or rule. A downgrade leaves the three nullable.

Revision ID: c8e5a1d3f7b4
Revises: f2a7c9d4e1b6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c8e5a1d3f7b4"
down_revision: str | tuple[str, ...] | None = "f2a7c9d4e1b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("action_runs") as batch:
        batch.alter_column("policy", existing_type=sa.String(), nullable=True)
        batch.alter_column("policy_version", existing_type=sa.Integer(), nullable=True)
        batch.alter_column("rule", existing_type=sa.String(), nullable=True)


def downgrade() -> None:
    """Leave the columns nullable: the release before writes all three."""
