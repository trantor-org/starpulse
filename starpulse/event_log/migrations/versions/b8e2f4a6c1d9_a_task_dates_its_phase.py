"""A task's row holds when it entered its phase.

Revision ID: b8e2f4a6c1d9
Revises: d7c2a5f9e3b1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b8e2f4a6c1d9"
down_revision: str | tuple[str, ...] | None = "d7c2a5f9e3b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("phase_entered_on", sa.DateTime(), nullable=True))


def downgrade() -> None:
    """Leave the column: the release before ignores it."""
