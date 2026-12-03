"""Add the table of the task each session was dispatched to, so a session's spend bills to it from its first request.

It is created empty: a session dispatched before this release has no row and bills to no task. The release before this
one neither reads nor writes it.

Revision ID: 0111
Revises: 0110
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0111"
down_revision: str | tuple[str, ...] | None = "0110"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "starpulse_session_tasks",
        sa.Column("harness", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.Column("task", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("harness", "session"),
        if_not_exists=True,
    )


def downgrade() -> None:
    raise NotImplementedError("the table is additive, not dropped")
