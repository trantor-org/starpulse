"""Drop `tasks.checkpoint`: a park's note is a task comment, which revision e8b3f5a1c9d4 made of each stored one.

The release before this one still declares the column, so the drop is marked: a rollback runs `downgrade`, which adds
the column back, empty.

Revision ID: f7c2a9e4b1d8
Revises: c5a9e2f7d1b4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f7c2a9e4b1d8"
down_revision: str | tuple[str, ...] | None = "c5a9e2f7d1b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def upgrade() -> None:
    op.drop_column("tasks", "checkpoint")


def downgrade() -> None:
    op.add_column("tasks", sa.Column("checkpoint", sa.JSON(), nullable=True))
