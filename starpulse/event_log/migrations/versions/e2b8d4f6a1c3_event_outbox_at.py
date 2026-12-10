"""Keep what a reader of the events stream and of the newest events needs beyond the events table.

The outbox keeps when each event was appended, so a reader of the stream reads the time the table read. A newest event of
a machine that keeps no history keeps its fields, copied here from the events table, so no reader joins that table.

Additive: a release before this one writes neither, and a row without them reads as one from before they were kept.

Revision ID: e2b8d4f6a1c3
Revises: b8d2f4a6c1e3
"""

import sqlalchemy as sa
from alembic import op

revision: str = "e2b8d4f6a1c3"
down_revision: str | tuple[str, ...] | None = "b8d2f4a6c1e3"
branch_labels = None
depends_on = None


def _missing(table: str, column: str) -> bool:
    return column not in {found["name"] for found in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if _missing("event_outbox", "at"):
        with op.batch_alter_table("event_outbox") as table:
            table.add_column(sa.Column("at", sa.Float(), nullable=True))
    if _missing("latest_events", "fields"):
        with op.batch_alter_table("latest_events") as table:
            table.add_column(sa.Column("fields", sa.JSON(), nullable=True))
        op.execute(
            "UPDATE latest_events SET fields = (SELECT events.fields FROM events WHERE events.event_id = latest_events.event_id)"
        )


def downgrade() -> None:
    """The columns are additive, so a downgrade keeps them."""
