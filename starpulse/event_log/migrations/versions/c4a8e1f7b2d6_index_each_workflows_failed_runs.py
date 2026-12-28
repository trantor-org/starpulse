"""Index each workflow's failed runs apart, so a jobs read finds the day's newest without walking its history.

The index is derived, so the release before this one runs with it present and a rollback drops it.

Revision ID: c4a8e1f7b2d6
Revises: d5b2f9a4c8e3
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4a8e1f7b2d6"
down_revision: str | tuple[str, ...] | None = "d5b2f9a4c8e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_runs_failed",
        "runs",
        ["instance", "workflow", "started_on", "finished_on"],
        sqlite_where=sa.text("status = 'failed'"),
    )


def downgrade() -> None:
    op.drop_index("ix_runs_failed", table_name="runs")
