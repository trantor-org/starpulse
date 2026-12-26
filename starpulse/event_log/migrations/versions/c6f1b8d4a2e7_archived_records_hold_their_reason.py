"""Each doc, milestone, machine and policy row holds why it was archived, null when no reason was given.

Revision ID: c6f1b8d4a2e7
Revises: a7d4f1c9e6b2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c6f1b8d4a2e7"
down_revision: str | tuple[str, ...] | None = "a7d4f1c9e6b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("documents", "milestones", "machines", "policies")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("archive_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    # in place, not by a batch's table copy: the triggers on `tasks` name `milestones`, which a copy drops
    for table in _TABLES:
        op.drop_column(table, "archive_reason")
