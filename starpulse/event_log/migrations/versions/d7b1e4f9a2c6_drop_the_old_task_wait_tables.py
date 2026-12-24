"""Drop `task_dependencies` and `task_criterion_waits`: `task_waits` replaced them, and the release before this one
classes them dead.

A rollback runs `downgrade`, which creates the tables empty; the downgrade of `b9d3f6a1c8e4` fills them from the waits.

Revision ID: d7b1e4f9a2c6
Revises: c3f8a1d6e9b4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d7b1e4f9a2c6"
down_revision: str | tuple[str, ...] | None = "c3f8a1d6e9b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def _task(name: str) -> sa.Column:
    target = sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
    return sa.Column(name, sa.String(), target, nullable=False)


def upgrade() -> None:
    op.drop_table("task_criterion_waits")
    op.drop_table("task_dependencies")


def downgrade() -> None:
    op.create_table(
        "task_dependencies",
        sa.Column("id", sa.String(), primary_key=True),
        _task("task_id"),
        _task("depends_on_task_id"),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("done", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("kind", sa.String(), nullable=False, server_default="task"),
        sa.Column("source", sa.String(), nullable=True),
        sa.UniqueConstraint("task_id", "depends_on_task_id"),
        sa.Index("ix_task_dependencies_depends_on", "depends_on_task_id"),
    )
    op.create_table(
        "task_criterion_waits",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "task_dependency_id",
            sa.String(),
            sa.ForeignKey("task_dependencies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "task_criterion_id", sa.String(), sa.ForeignKey("task_criteria.id", ondelete="CASCADE"), nullable=False
        ),
        sa.UniqueConstraint("task_dependency_id", "task_criterion_id"),
        sa.Index("ix_task_criterion_waits_criterion", "task_criterion_id"),
    )
