"""Keep the status the scheduler last published in one row, so a read answers from the database.

The table is empty until the scheduler worker publishes, which it does as it starts. A downgrade leaves the table.

Revision ID: b6e2f8a4c1d9
Revises: e1b7c4a9d2f6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b6e2f8a4c1d9"
down_revision: str | tuple[str, ...] | None = "e1b7c4a9d2f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "scheduler_status",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("slot", sa.Integer(), nullable=False),
        sa.Column("status", sa.JSON(), nullable=False),
        sa.CheckConstraint("slot = 1", name="ck_scheduler_status_one_row"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slot"),
        if_not_exists=True,  # a downgrade leaves the table
    )


def downgrade() -> None:
    """Leave the table: the release before ignores it."""
