"""Drop the dead `lane_changes` table once every row is a `board` machine event.

Revision a8d4c2e6f0b1 copied each row into `machine_events`, and the release since has not read or written the table.
The drop refuses while a row's event id has no `board` event. Downgrade recreates the table empty.

Revision ID: c5e1a7d39b24
Revises: 4e8b2d6f1a93
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5e1a7d39b24"
down_revision: str | tuple[str, ...] | None = "4e8b2d6f1a93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if "lane_changes" not in sa.inspect(bind).get_table_names():
        return
    missing = bind.execute(
        sa.text(
            "SELECT count(*) FROM lane_changes l WHERE NOT EXISTS "
            "(SELECT 1 FROM machine_events m WHERE m.machine = 'board' AND m.event_id = l.event_id)"
        )
    ).scalar()
    if missing:
        raise RuntimeError(f"{missing} lane_changes rows have no board machine event; not dropping the table")
    op.drop_table("lane_changes")


def downgrade() -> None:
    op.create_table(
        "lane_changes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(), nullable=False, unique=True),
        sa.Column("old_status", sa.String()),
        sa.Column("new_status", sa.String(), nullable=False),
        sa.Column("state_id", sa.String(36)),
        sa.Column("observed_at", sa.Float(), nullable=False),
        sa.Column("actor", sa.String()),
        sa.Column("task_uuid", sa.String(), nullable=False),
        sa.Column("machine_version", sa.String()),
        sa.ForeignKeyConstraint(
            ["task_uuid"],
            ["tasks.uuid"],
            name="fk_lane_changes_task_uuid_tasks",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    op.create_index("ix_lane_changes_task_uuid", "lane_changes", ["task_uuid", "observed_at"])
    op.create_index("ix_lane_changes_observed", "lane_changes", ["observed_at", "id"])
