"""Drop `event_outbox.claimed_by`: one relay publishes every event, so no relay claims a row.

The release before this one still declares the column, so the drop is marked: a rollback runs `downgrade`, which adds
it back empty. The value only named a running relay.

Revision ID: b6e1f3a8c942
Revises: a4c9e1f7b3d2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b6e1f3a8c942"
down_revision: str | tuple[str, ...] | None = "a4c9e1f7b3d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def upgrade() -> None:
    op.drop_column("event_outbox", "claimed_by")


def downgrade() -> None:
    op.add_column("event_outbox", sa.Column("claimed_by", sa.String(), nullable=True))
