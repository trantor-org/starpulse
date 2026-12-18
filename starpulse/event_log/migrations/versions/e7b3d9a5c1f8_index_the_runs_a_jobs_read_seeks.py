"""Index each workflow's runs by start with the status and finish the jobs read tests, and its unsettled runs apart.

The indexes are derived, so the release before this one runs with them present and a rollback drops them.

Revision ID: e7b3d9a5c1f8
Revises: a3d7c1e9f5b2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7b3d9a5c1f8"
down_revision: str | tuple[str, ...] | None = "a3d7c1e9f5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_runs_history", "runs", ["instance", "workflow", "started_at", "status", "finished_at"])
    op.create_index(
        "ix_runs_unsettled",
        "runs",
        ["instance", "workflow"],
        sqlite_where=sa.text("status IN ('not_started', 'queued', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("ix_runs_unsettled", table_name="runs")
    op.drop_index("ix_runs_history", table_name="runs")
