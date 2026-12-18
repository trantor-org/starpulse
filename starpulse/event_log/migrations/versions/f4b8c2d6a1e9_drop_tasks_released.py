"""Drop `tasks.released`: no claim is released any more, so nothing reads a release record.

The release before this one still declares the column, so the drop is marked: a rollback runs `downgrade`, which adds
it back empty. The event log keeps every `Released` Event, which folds to an empty assignee.

Revision ID: f4b8c2d6a1e9
Revises: e7b2c9d4a1f6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f4b8c2d6a1e9"
down_revision: str | tuple[str, ...] | None = "e7b2c9d4a1f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def upgrade() -> None:
    op.drop_column("tasks", "released")


def downgrade() -> None:
    op.add_column("tasks", sa.Column("released", sa.JSON(), nullable=True))
