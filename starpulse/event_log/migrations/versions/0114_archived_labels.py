"""Hold the labels in the archive index, so a labelled read of the archive skips other rows.

Revision ID: 0114
Revises: 0113
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0114"
down_revision: str | tuple[str, ...] | None = "0113"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX, _TABLE = "ix_starpulse_tasks_archived_updated", "starpulse_tasks"


def _rebuild(*extra: str) -> None:
    op.drop_index(_INDEX, table_name=_TABLE)
    columns = [sa.text("updated_at DESC"), "id", *extra]
    op.create_index(_INDEX, _TABLE, columns, sqlite_where=sa.text("archived = 1"))


def upgrade() -> None:
    _rebuild("labels")


def downgrade() -> None:
    _rebuild()
