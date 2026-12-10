"""Drop the dead `traces` table.

Nothing reads or writes it since the skill cases became metrics, and the release before this one classed it dead.
Downgrade recreates it empty with its indexes and task foreign key.

Revision ID: c8e1a4d7f302
Revises: c3e7a1f95d28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c8e1a4d7f302"
down_revision: str | tuple[str, ...] | None = "c3e7a1f95d28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "traces" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("traces")


def downgrade() -> None:
    op.create_table(
        "traces",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("harness", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("skill", sa.String(), nullable=False),
        sa.Column("started_at", sa.Float(), nullable=False),
        sa.Column("ended_at", sa.Float(), nullable=False),
        sa.Column("activities", sa.JSON(), nullable=False),
        sa.Column("cluster_key", sa.String(), nullable=False),
        sa.Column("unfinished", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("harness", "session", "task_id", "skill", "started_at"),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_traces_task_id_tasks",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    op.create_index("ix_traces_cluster_key", "traces", ["cluster_key"])
    op.create_index("ix_traces_task_id", "traces", ["task_id", "started_at"])
