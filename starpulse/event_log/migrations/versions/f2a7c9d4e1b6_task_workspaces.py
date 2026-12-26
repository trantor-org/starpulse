"""Keep a row for each task's workspace, in `workspaces`. A downgrade leaves the table.

Revision ID: f2a7c9d4e1b6
Revises: a3f7c1d9e5b2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f2a7c9d4e1b6"
down_revision: str | tuple[str, ...] | None = "a3f7c1d9e5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    task = sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
    op.create_table(
        "workspaces",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("task_id", sa.String(), task, nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("folder", sa.String(), nullable=False),
        sa.Column("made_on", sa.DateTime(), nullable=False),
        sa.Column("ready_on", sa.DateTime()),
        sa.Column("removed_on", sa.DateTime()),
        sa.CheckConstraint("kind IN ('harness', 'commands')", name="ck_workspaces_kind"),
        sa.UniqueConstraint("task_id"),
        if_not_exists=True,  # a downgrade leaves the table
    )


def downgrade() -> None:
    """Leave the table: the release before ignores it."""
