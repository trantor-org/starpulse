"""Keep the Star Map geometry worked out from the machines in `machine_geometry`, so a start reads it.

The table starts empty: `starpulse migrate` fills it after the chain. A downgrade leaves it, since the release before
ignores it.

Revision ID: d2b6f9a4c8e1
Revises: c9a4e2f7b1d6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d2b6f9a4c8e1"
down_revision: str | tuple[str, ...] | None = "c9a4e2f7b1d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "machine_geometry",
        sa.Column("level", sa.String(), primary_key=True),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("layout", sa.JSON(), nullable=False),
        sa.Column("updated_on", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    """Leave the table: the release before ignores it."""
