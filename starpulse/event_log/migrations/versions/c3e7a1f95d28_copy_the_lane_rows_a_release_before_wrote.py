"""Copy the `lane_changes` rows a release before `a8d4c2e6f0b1` wrote after it ran.

A server child of that older release served against the migrated store during a deploy and wrote its lane moves to
`lane_changes`, which this release never reads. Each such row becomes a `board` machine event under its event id, as
`a8d4c2e6f0b1` copied it; a row an event already holds is not copied. The rows cannot be told from the first copy's, so
downgrade keeps them.

Revision ID: c3e7a1f95d28
Revises: 31f0d13fe7ac
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3e7a1f95d28"
down_revision: str | tuple[str, ...] | None = "31f0d13fe7ac"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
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
    pass
