"""Mark the outbox events the machine placer placed: the placer's replay guard, so no reader compares outbox numbers.

Revision ID: c1f4a8d27e93
Revises: c4a8f2b6d1e3
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c1f4a8d27e93"
down_revision: str | tuple[str, ...] | None = "c4a8f2b6d1e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("event_outbox", sa.Column("placed", sa.Boolean(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("event_outbox") as batch:
        batch.drop_column("placed")
