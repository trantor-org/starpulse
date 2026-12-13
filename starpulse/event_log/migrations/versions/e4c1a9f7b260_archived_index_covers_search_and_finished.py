"""Widen the archive index to hold each Task's title, state and lane entry, so `GET /api/tasks` searches and counts the
finished archive from the index alone.

Revision ID: e4c1a9f7b260
Revises: e8b2d5c9a417
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4c1a9f7b260"
down_revision: str | tuple[str, ...] | None = "e8b2d5c9a417"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_tasks_archived_updated"
_HELD = ("key", "labels")


def _rebuild(*columns: str) -> None:
    op.drop_index(_INDEX, "tasks", if_exists=True)
    op.create_index(_INDEX, "tasks", [sa.text("updated_at DESC"), *columns], sqlite_where=sa.text("archived = 1"))


def upgrade() -> None:
    _rebuild(*_HELD, "title", "state_id", "entered_at")


def downgrade() -> None:
    _rebuild(*_HELD)
