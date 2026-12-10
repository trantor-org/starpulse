"""A task's lane moves are `board` machine events: every `lane_changes` row is copied into `machine_events`.

Each row becomes a `machine_events` row of the `board` machine under its event id: the event is `to_<lane>`, the state the
lane entered, and the time, actor and machine version carry over. The lane a task left is read from its row before, so
`old_status` and `state_id` are not copied. A row whose event id another event already holds is not copied. Nothing
reads or writes `lane_changes` after this release, which keeps the rows the release before reads; a later release drops
it. Downgrade removes the copies and the index.

Revision ID: a8d4c2e6f0b1
Revises: b6d2f81c4a37
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a8d4c2e6f0b1"
down_revision: str | tuple[str, ...] | None = "b6d2f81c4a37"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_machine_events_machine"


def upgrade() -> None:
    op.create_index(_INDEX, "machine_events", ["machine", "occurred_at"], if_not_exists=True)
    if "lane_changes" in sa.inspect(op.get_bind()).get_table_names():
        op.execute(
            sa.text(
                "INSERT INTO machine_events (event_id, machine, event, actor, occurred_at, task_uuid, state, machine_version) "
                "SELECT l.event_id, 'board', 'to_' || l.new_status, l.actor, l.observed_at, l.task_uuid, l.new_status, "
                "l.machine_version FROM lane_changes l "
                "WHERE NOT EXISTS (SELECT 1 FROM machine_events m WHERE m.event_id = l.event_id) ORDER BY l.id"
            )
        )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM machine_events WHERE machine = 'board' AND event_id IN (SELECT event_id FROM lane_changes)"
        )
    )
    op.drop_index(_INDEX, "machine_events")
