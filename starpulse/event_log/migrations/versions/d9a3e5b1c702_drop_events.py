"""Drop the events table.

The release before this one neither reads nor writes it, and classes it dead: `c4d81f2a7b36` moved its cursor sequence to
`event_outbox`.

Revision ID: d9a3e5b1c702
Revises: c4d81f2a7b36
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d9a3e5b1c702"
down_revision: str | tuple[str, ...] | None = "c4d81f2a7b36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

renames_or_drops = True


def upgrade() -> None:
    op.drop_table("events", if_exists=True)


def downgrade() -> None:
    """The table comes back empty: its rows are already in JetStream and the history tables."""
    op.create_table(
        "events",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("stream", sa.String, nullable=False),
        sa.Column("event_id", sa.String, nullable=False, unique=True),
        sa.Column("fields", sa.JSON, nullable=False),
        sa.Column("at", sa.Float, nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_events_stream", "events", ["stream", "id"])
    op.create_index("ix_events_at", "events", ["at"])
