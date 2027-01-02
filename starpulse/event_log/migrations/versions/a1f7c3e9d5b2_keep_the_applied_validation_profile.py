"""Keep the rules of the owner's validation profile as applied, their revision and the file last refused.

A store from before it holds none, so no rule is applied. A rollback leaves the table, which the release before ignores.

Revision ID: a1f7c3e9d5b2
Revises: 9ee1a39d0925
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1f7c3e9d5b2"
down_revision: str | tuple[str, ...] | None = "9ee1a39d0925"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "validation_profile",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("slot", sa.Integer(), nullable=False, unique=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("rules", sa.JSON(), nullable=False),
        sa.Column("refused_file", sa.String()),
        sa.Column("refused_reason", sa.String()),
        sa.CheckConstraint("slot = 1", name="ck_validation_profile_one_row"),
        if_not_exists=True,  # a downgrade leaves the table
    )


def downgrade() -> None:
    """Leave the table: the release before ignores it."""
