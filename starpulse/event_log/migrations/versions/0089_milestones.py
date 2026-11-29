"""Store each milestone as a row written with its `milestone-*` event.

The table is created empty: a milestone the API creates after this release is written here, and the milestone files
stay the read path for the rest until the import slice.

Revision ID: 0089
Revises: 0088
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0089"
down_revision: str | tuple[str, ...] | None = "0088"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "starpulse_milestones",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("uuid", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False, server_default=""),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("retro", sa.Text(), nullable=False, server_default=""),
        sa.Column("specs", sa.JSON(), nullable=False),
        sa.Column("adrs", sa.JSON(), nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("at", sa.Float(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False),
        if_not_exists=True,
    )


def downgrade() -> None:
    raise NotImplementedError("the table is additive, not dropped")
