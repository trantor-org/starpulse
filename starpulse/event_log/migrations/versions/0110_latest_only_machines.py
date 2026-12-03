"""Keep only the newest event of each name for the harness and pr-checks machines.

Seeds `starpulse_latest_events` from the newest stored row of each (machine, task or run, event name), then deletes
those machines' machine-event rows and Stays. Their moves stay counted in the daily report.

Revision ID: 0110
Revises: 0109
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0110"
down_revision: str | tuple[str, ...] | None = "0109"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MACHINES = ("harness", "pr-checks")
_COLUMNS = "event_id, run, machine, event, actor, occurred_at, sha, task_uuid, state, machine_version"


def upgrade() -> None:
    if "starpulse_latest_events" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "starpulse_latest_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("event_id", sa.String(), nullable=False, unique=True),
            sa.Column("run", sa.String()),
            sa.Column("machine", sa.String(), nullable=False),
            sa.Column("event", sa.String(), nullable=False),
            sa.Column("actor", sa.String()),
            sa.Column("occurred_at", sa.Float(), nullable=False),
            sa.Column("sha", sa.String()),
            sa.Column("task_uuid", sa.String()),
            sa.Column("state", sa.String()),
            sa.Column("machine_version", sa.String()),
        )
        op.create_index(
            "ix_starpulse_latest_events_task_uuid", "starpulse_latest_events", ["task_uuid", "machine", "event"]
        )
        op.create_index("ix_starpulse_latest_events_run", "starpulse_latest_events", ["run", "machine", "event"])
    marks = ", ".join(f"'{name}'" for name in _MACHINES)
    op.execute(
        sa.text(
            f"INSERT OR IGNORE INTO starpulse_latest_events ({_COLUMNS}) SELECT {_COLUMNS} FROM ("
            f"SELECT {_COLUMNS}, ROW_NUMBER() OVER (PARTITION BY machine, task_uuid, run, event "
            "ORDER BY occurred_at DESC, id DESC) AS rank "
            f"FROM starpulse_machine_events WHERE machine IN ({marks})) WHERE rank = 1"
        )
    )
    for table in ("starpulse_machine_events", "starpulse_stays"):
        op.execute(sa.text(f"DELETE FROM {table} WHERE machine IN ({marks})"))


def downgrade() -> None:
    raise NotImplementedError("the deleted history is not kept")
