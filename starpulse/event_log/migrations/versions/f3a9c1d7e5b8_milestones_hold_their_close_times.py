"""Milestones hold the time their last open task ended.

The time is stored because the 30-day deletion removes the tasks it would be derived from. Triggers on `tasks`, and on a
state's role, keep it, so every write that ends, reopens or moves a task sets or clears it in that same write, whichever
code makes it; a deletion fires none. A later revision that rebuilds `tasks`, `milestones` or `machine_states` drops
these triggers first and creates them again.

A task has ended when it is archived or its state plays the done or final role. Milestones already finished get no time
here.

Revision ID: f3a9c1d7e5b8
Revises: c8e2a5f1b7d4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f3a9c1d7e5b8"
down_revision: str | tuple[str, ...] | None = "c8e2a5f1b7d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ENDING = "{row}.role IN ('done', 'final')"
_ENDED = (
    "({row}.archived_on IS NOT NULL OR EXISTS"
    f" (SELECT 1 FROM machine_states AS s WHERE s.id = {{row}}.state_id AND {_ENDING.format(row='s')}))"
)
_NEW_ENDED, _OLD_ENDED, _HELD_ENDED = (_ENDED.format(row=row) for row in ("NEW", "OLD", "held"))
#: Close each milestone `{which}` picks at the time `{at}`, once it holds a task and none that is open.
_CLOSE = (
    "UPDATE milestones SET closed_on = {at} WHERE {which} AND closed_on IS NULL"
    " AND EXISTS (SELECT 1 FROM tasks WHERE milestone_id = milestones.id)"
    f" AND NOT EXISTS (SELECT 1 FROM tasks AS held WHERE held.milestone_id = milestones.id AND NOT {_HELD_ENDED})"
)
_CLOSE_JOINED = _CLOSE.format(at="NEW.updated_on", which="id = NEW.milestone_id")
_CLOSE_LEFT = _CLOSE.format(at="NEW.updated_on", which="id = OLD.milestone_id")
_OPEN = "UPDATE milestones SET closed_on = NULL WHERE id = NEW.milestone_id AND closed_on IS NOT NULL"
_WRITTEN = "UPDATE OF state_id, archived_on, milestone_id ON tasks"
_MOVED = "OLD.milestone_id IS NOT NEW.milestone_id"
#: A state gaining or losing its end moves no task row: these act on the milestones of the tasks in it, at the clock's
#: time, spelled as the store spells one.
_NEW_ENDS, _OLD_ENDS = (f"coalesce({_ENDING.format(row=row)}, 0)" for row in ("NEW", "OLD"))
_ROLE = "UPDATE OF role ON machine_states"
_CLOSE_STATE = _CLOSE.format(
    at="strftime('%Y-%m-%d %H:%M:%f', 'now') || '000'",
    which="id IN (SELECT milestone_id FROM tasks WHERE state_id = NEW.id)",
)
_OPEN_STATE = (
    "UPDATE milestones SET closed_on = NULL WHERE closed_on IS NOT NULL"
    " AND id IN (SELECT milestone_id FROM tasks WHERE state_id = NEW.id AND archived_on IS NULL)"
)

#: Each trigger's name: the write it follows, the condition it needs and what it does.
_TRIGGERS = {
    "tg_tasks_insert_opens_milestone": ("INSERT ON tasks", f"NOT {_NEW_ENDED}", _OPEN),
    "tg_tasks_insert_closes_milestone": ("INSERT ON tasks", _NEW_ENDED, _CLOSE_JOINED),
    "tg_tasks_update_opens_milestone": (_WRITTEN, f"NOT {_NEW_ENDED}", _OPEN),
    "tg_tasks_update_closes_milestone": (
        _WRITTEN,
        f"{_NEW_ENDED} AND (NOT {_OLD_ENDED} OR {_MOVED})",
        _CLOSE_JOINED,
    ),
    "tg_tasks_leaving_closes_milestone": (_WRITTEN, f"{_MOVED} AND NOT {_OLD_ENDED}", _CLOSE_LEFT),
    "tg_states_end_closes_milestones": (_ROLE, f"{_NEW_ENDS} AND NOT {_OLD_ENDS}", _CLOSE_STATE),
    "tg_states_end_opens_milestones": (_ROLE, f"{_OLD_ENDS} AND NOT {_NEW_ENDS}", _OPEN_STATE),
}


def upgrade() -> None:
    op.add_column("milestones", sa.Column("closed_on", sa.DateTime(timezone=True), nullable=True))
    for name, (write, when, then) in _TRIGGERS.items():
        op.execute(f"CREATE TRIGGER {name} AFTER {write} WHEN {when} BEGIN {then}; END")


def downgrade() -> None:
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER {name}")
    with op.batch_alter_table("milestones") as batch:
        batch.drop_column("closed_on")
