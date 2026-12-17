"""Give each task the red seed that reopened it and the green seed that cleared it.

The column holds `{check, commit, pipeline, cleared}` from the task's `SeedReopened` and `SeedCleared` Events, null for a task
no seed reopened. A rollback leaves the column, which the release before ignores.

Revision ID: a3d7c1e9f5b2
Revises: d3a7f1c8e5b2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3d7c1e9f5b2"
down_revision: str | tuple[str, ...] | None = "d3a7f1c8e5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("seed", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Leave the column: the release before ignores it, and dropping one needs the release that stopped using it."""
