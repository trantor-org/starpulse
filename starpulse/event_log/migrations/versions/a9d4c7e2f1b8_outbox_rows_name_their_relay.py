"""Name the relay publishing each outbox row, so the drain leaves a live writer's rows to it.

Revision ID: a9d4c7e2f1b8
Revises: d7a2f4c9b6e1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9d4c7e2f1b8"
down_revision: str | tuple[str, ...] | None = "d7a2f4c9b6e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("event_outbox", sa.Column("claimed_by", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("event_outbox") as batch:
        batch.drop_column("claimed_by")
