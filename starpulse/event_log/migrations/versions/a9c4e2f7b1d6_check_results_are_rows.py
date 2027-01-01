"""Keep what each policy command naming a result printed, in `check_results`. A downgrade leaves the table.

Revision ID: a9c4e2f7b1d6
Revises: d5b8e1a4c7f2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9c4e2f7b1d6"
down_revision: str | tuple[str, ...] | None = "d5b8e1a4c7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    task = sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
    op.create_table(
        "check_results",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("task_id", sa.String(), task, nullable=False),
        sa.Column("pull_request_id", sa.String()),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("verdict", sa.String(), nullable=False),
        sa.Column("head_sha", sa.String()),
        sa.Column("details", sa.String()),
        sa.Column("recorded_on", sa.DateTime(), nullable=False),
        sa.CheckConstraint("verdict IN ('PASS', 'FAIL', 'ERROR')", name="ck_check_results_verdict"),
        if_not_exists=True,  # a downgrade leaves the table
    )
    op.create_index("ix_check_results_task", "check_results", ["task_id", "id"], if_not_exists=True)


def downgrade() -> None:
    """Leave the table: the release before ignores it."""
