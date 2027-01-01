"""Keep each change of a session's model or effort in `session_profile_history`, and number the changes of a row's pair.

Revision ID: b7e3c9a1f5d2
Revises: e6c2a9f4b1d7
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7e3c9a1f5d2"
down_revision: str | tuple[str, ...] | None = "e6c2a9f4b1d7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "session_profile_history",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("session_id", sa.String(), sa.ForeignKey("session_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("previous_model", sa.String()),
        sa.Column("previous_effort", sa.String()),
        sa.Column("model", sa.String()),
        sa.Column("effort", sa.String()),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        if_not_exists=True,  # a downgrade leaves the table
    )
    op.create_index(
        "ix_session_profile_history_session_id", "session_profile_history", ["session_id", "at"], if_not_exists=True
    )
    if "profile_seq" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("session_tasks")}:
        op.add_column("session_tasks", sa.Column("profile_seq", sa.Integer(), nullable=True))
    op.create_index("ix_session_tasks_profile_seq", "session_tasks", ["profile_seq"], if_not_exists=True)


def downgrade() -> None:
    """Leave the table and the column: the release before ignores them."""
