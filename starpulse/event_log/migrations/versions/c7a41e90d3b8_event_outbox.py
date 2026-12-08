"""Keep the events not yet acked by JetStream in an outbox.

Additive: a release before this one reads and writes none of it.

Revision ID: c7a41e90d3b8
Revises: b9c4e1a7d325
"""

import sqlalchemy as sa
from alembic import op

revision: str = "c7a41e90d3b8"
down_revision: str | tuple[str, ...] | None = "b9c4e1a7d325"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "event_outbox",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("stream", sa.String(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False, unique=True),
        sa.Column("fields", sa.JSON(), nullable=False),
        sqlite_autoincrement=True,
        if_not_exists=True,
    )


def downgrade() -> None:
    """The table is additive, so a downgrade keeps it."""
