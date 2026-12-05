"""Drop the step summaries, gaps and task verdicts tables.

The release before this one neither reads nor writes them, and classes them dead.

Revision ID: 20a8f31739a7
Revises: 8b26433ee2d7
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20a8f31739a7"
down_revision: str | tuple[str, ...] | None = "8b26433ee2d7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("starpulse_step_summaries", if_exists=True)
    op.drop_table("starpulse_gaps", if_exists=True)
    op.drop_table("starpulse_task_verdicts", if_exists=True)


def downgrade() -> None:
    """The tables come back empty: nothing read the rows they held."""
    op.create_table(
        "starpulse_step_summaries",
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("machine", sa.String, nullable=False),
        sa.Column("from_state", sa.String, nullable=False),
        sa.Column("to_state", sa.String, nullable=False),
        sa.Column("steps", sa.Integer, nullable=False),
        sa.Column("duration_s", sa.Float, nullable=False),
        sa.PrimaryKeyConstraint("day", "machine", "from_state", "to_state"),
    )
    op.create_table(
        "starpulse_gaps",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("stream", sa.String, nullable=False),
        sa.Column("after_id", sa.String, nullable=False),
        sa.Column("before_id", sa.String, nullable=False),
        sa.Column("lost", sa.Integer, nullable=False),
        sa.Column("noted_at", sa.Float, nullable=False),
    )
    op.create_index("ux_starpulse_gaps", "starpulse_gaps", ["stream", "after_id"], unique=True)
    op.create_table(
        "starpulse_task_verdicts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("event_id", sa.String, nullable=False, unique=True),
        sa.Column("lens", sa.String, nullable=False),
        sa.Column("round", sa.Integer, nullable=False),
        sa.Column("outcome", sa.String, nullable=False),
        sa.Column("reason", sa.String, nullable=False),
        sa.Column("occurred_at", sa.Float, nullable=False),
        sa.Column("task_uuid", sa.String, nullable=False),
    )
    op.create_index("ix_starpulse_task_verdicts_task_uuid", "starpulse_task_verdicts", ["task_uuid", "occurred_at"])
