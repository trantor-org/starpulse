"""Add `completed_on` to the archive index, so a count of the finished Tasks reads no archived row.

The index is derived, so the release before this one runs with either form and a rollback restores the earlier one.

Revision ID: d3a8f6c1e5b9
Revises: d8b2f4a6c1e9
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d3a8f6c1e5b9"
down_revision: str | tuple[str, ...] | None = "d8b2f4a6c1e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_tasks_archived_updated"
_COLUMNS = ("key", "labels", "title", "state_id", "entered_on", "archived_on")


def _rebuild(*columns: str) -> None:
    op.drop_index(_INDEX, table_name="tasks")
    held = [sa.text("updated_on DESC"), *columns]
    op.create_index(_INDEX, "tasks", held, sqlite_where=sa.text("archived_on IS NOT NULL"))


def upgrade() -> None:
    _rebuild(*_COLUMNS, "completed_on")


def downgrade() -> None:
    _rebuild(*_COLUMNS)
