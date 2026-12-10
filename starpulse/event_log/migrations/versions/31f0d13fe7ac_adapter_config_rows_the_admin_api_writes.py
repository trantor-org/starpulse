"""Add `adapter_config`, one row per adapter the Admin API enables and configures.

It only adds a table, so the release before this one still reads the store.

Revision ID: 31f0d13fe7ac
Revises: c7a41e9d2b58
Create Date: 2026-12-09 06:52:32.458479

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "31f0d13fe7ac"
down_revision: str | tuple[str, ...] | None = "c7a41e9d2b58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "adapter_config",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("name"),
        if_not_exists=True,
    )


def downgrade() -> None:
    """The table is additive, so a downgrade keeps it."""
