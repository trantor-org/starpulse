"""Drop `session_tasks.profile`: a start carries a model and effort, which the task row holds, so nothing writes it.

The release before this one still declares the column, so the drop is marked: a rollback runs `downgrade`, which adds
it back empty. A row an older release bound still holds a value that nothing reads; only the pre-deploy snapshot keeps it.

Revision ID: a9c4e7b2d513
Revises: a9d4c7e2f1b8
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9c4e7b2d513"
down_revision: str | tuple[str, ...] | None = "a9d4c7e2f1b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def upgrade() -> None:
    op.drop_column("session_tasks", "profile")


def downgrade() -> None:
    op.add_column("session_tasks", sa.Column("profile", sa.String()))
