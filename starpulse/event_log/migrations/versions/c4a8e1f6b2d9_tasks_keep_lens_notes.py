"""Give each task a list of lens notes, null until a writer lists them.

Revision ID: c4a8e1f6b2d9
Revises: b6d2f9a4c7e1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4a8e1f6b2d9"
down_revision: str | tuple[str, ...] | None = "b6d2f9a4c7e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("lens_notes", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("tasks", "lens_notes")  # no batch: rebuilding `tasks` would drop its triggers
