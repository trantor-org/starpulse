"""Index what the machine history list filters, orders and counts by.

The indexes of `machine_events` gain the fields the list reads, and a narrow one counts them all. The newest step of a
machine row gets its own, as does the time a task entered its lane. All are derived, so the release before this one runs
with them present and a rollback restores the narrower ones.

Revision ID: c8f3a6d1b9e4
Revises: d6f1b9c3a7e2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c8f3a6d1b9e4"
down_revision: str | tuple[str, ...] | None = "d6f1b9c3a7e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEWEST_AT = "CAST(round(json_extract(trail, '$[#-1].at') * 1000000) AS INTEGER)"
_NEWEST_EVENT = "json_extract(trail, '$[#-1].event')"


#: Each index of `machine_events` by the end of its name: its columns before, and those the list reads too.
_READ = {
    "task_id": (["task_id", "machine_id", "occurred_on"], ["seq"]),
    "run": (["run", "machine_id", "occurred_on"], ["seq"]),
    "machine": (["machine_id", "occurred_on"], ["seq", "task_id", "run"]),
}

#: What a filter seeks the events of a machine by.
_SOUGHT = {"ix_machine_events_state": "state_id", "ix_machine_events_event": "event"}


def _index_events(*, read: bool) -> None:
    for name, (columns, more) in _READ.items():
        op.drop_index(f"ix_machine_events_{name}", table_name="machine_events")
        op.create_index(f"ix_machine_events_{name}", "machine_events", [*columns, *(more if read else ())])


def upgrade() -> None:
    op.create_index("ix_machine_events_every", "machine_events", ["machine_id"])
    op.create_index("ix_tasks_entered", "tasks", ["entered_on", "state_id"])
    _index_events(read=True)
    for name, column in _SOUGHT.items():
        op.create_index(name, "machine_events", ["machine_id", column, "occurred_on", "seq", "task_id", "run"])
    newest = ["machine_id", sa.text(_NEWEST_AT), "id", "state_id", sa.text(_NEWEST_EVENT)]
    op.create_index("ix_machine_tasks_newest_step", "machine_tasks", newest)


def downgrade() -> None:
    op.drop_index("ix_machine_events_every", table_name="machine_events")
    op.drop_index("ix_tasks_entered", table_name="tasks")
    op.drop_index("ix_machine_tasks_newest_step", table_name="machine_tasks")
    for name in _SOUGHT:
        op.drop_index(name, table_name="machine_events")
    _index_events(read=False)
