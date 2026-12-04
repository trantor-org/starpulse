"""Index the archived Tasks by milestone, newest first, so a page or a count of one milestone's reads only its own.

Revision ID: 0112
Revises: 0111
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0112"
down_revision: str | tuple[str, ...] | None = "0111"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX, _TABLE = "ix_starpulse_tasks_archived_milestone", "starpulse_tasks"


def upgrade() -> None:
    columns = ["milestone", sa.text("updated_at DESC"), "id"]
    op.create_index(_INDEX, _TABLE, columns, sqlite_where=sa.text("archived = 1"))


def downgrade() -> None:
    op.drop_index(_INDEX, table_name=_TABLE)
