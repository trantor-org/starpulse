"""Milestones close when their last open task reaches a state the Board machine marks as an end.

The triggers read the roles `done` and `final`, which a board's own role list need not spell. They now read the end mark
of the active Board version, a state it marks final or names in `rests`. The activation that changes it opens and closes
the milestones itself, so the triggers on a state's role are dropped.

Revision ID: b3e8d5a1c9f2
Revises: a7d2e9c4b1f6
"""

from collections.abc import Mapping, Sequence

from alembic import op

revision: str = "b3e8d5a1c9f2"
down_revision: str | tuple[str, ...] | None = "a7d2e9c4b1f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTIVE = (
    "FROM machines AS m JOIN machine_active AS a ON a.machine_id = m.id"
    " JOIN machine_versions AS v ON v.id = a.machine_version_id,"
)
_STATE = 'JOIN machine_states AS s ON s.machine_id = m.id AND s."key"'
_END_IDS = (
    f"SELECT s.id {_ACTIVE} json_each(v.document, '$.rests') AS r {_STATE} = r.value WHERE m.name = 'board'"
    f" UNION ALL SELECT s.id {_ACTIVE} json_each(v.document, '$.states') AS j {_STATE} = j.key"
    " WHERE m.name = 'board' AND json_extract(j.value, '$.final')"
)
_BY_MARK = f"coalesce({{row}}.state_id IN ({_END_IDS}), 0)"
_BY_ROLE = "EXISTS (SELECT 1 FROM machine_states AS s WHERE s.id = {row}.state_id AND s.role IN ('done', 'final'))"
_NOW = "strftime('%Y-%m-%d %H:%M:%f', 'now') || '000'"
_WRITTEN = "UPDATE OF state_id, archived_on, milestone_id ON tasks"
_MOVED = "OLD.milestone_id IS NOT NEW.milestone_id"
_ROLE = "UPDATE OF role ON machine_states"
_NEW_ROLE, _OLD_ROLE = (f"coalesce({row}.role IN ('done', 'final'), 0)" for row in ("NEW", "OLD"))


def _ended(by: str, row: str) -> str:
    return f"({row}.archived_on IS NOT NULL OR {by.format(row=row)})"


def _close(by: str, at: str, which: str) -> str:
    """Close each milestone `which` picks at the time `at`, once it holds a task and none that is open."""
    return (
        f"UPDATE milestones SET closed_on = {at} WHERE {which} AND closed_on IS NULL"
        " AND EXISTS (SELECT 1 FROM tasks WHERE milestone_id = milestones.id)"
        f" AND NOT EXISTS (SELECT 1 FROM tasks AS held WHERE held.milestone_id = milestones.id"
        f" AND NOT {_ended(by, 'held')})"
    )


def _task_triggers(by: str) -> dict[str, tuple[str, str, str]]:
    """Each trigger on `tasks`: the write it follows, the condition it needs and what it does."""
    new, old = _ended(by, "NEW"), _ended(by, "OLD")
    joined = _close(by, "NEW.updated_on", "id = NEW.milestone_id")
    opened = "UPDATE milestones SET closed_on = NULL WHERE id = NEW.milestone_id AND closed_on IS NOT NULL"
    return {
        "tg_tasks_insert_opens_milestone": ("INSERT ON tasks", f"NOT {new}", opened),
        "tg_tasks_insert_closes_milestone": ("INSERT ON tasks", new, joined),
        "tg_tasks_update_opens_milestone": (_WRITTEN, f"NOT {new}", opened),
        "tg_tasks_update_closes_milestone": (_WRITTEN, f"{new} AND (NOT {old} OR {_MOVED})", joined),
        "tg_tasks_leaving_closes_milestone": (
            _WRITTEN,
            f"{_MOVED} AND NOT {old}",
            _close(by, "NEW.updated_on", "id = OLD.milestone_id"),
        ),
    }


def _role_triggers() -> dict[str, tuple[str, str, str]]:
    close = _close(_BY_ROLE, _NOW, "id IN (SELECT milestone_id FROM tasks WHERE state_id = NEW.id)")
    opened = (
        "UPDATE milestones SET closed_on = NULL WHERE closed_on IS NOT NULL"
        " AND id IN (SELECT milestone_id FROM tasks WHERE state_id = NEW.id AND archived_on IS NULL)"
    )
    return {
        "tg_states_end_closes_milestones": (_ROLE, f"{_NEW_ROLE} AND NOT {_OLD_ROLE}", close),
        "tg_states_end_opens_milestones": (_ROLE, f"{_OLD_ROLE} AND NOT {_NEW_ROLE}", opened),
    }


def _replace(dropped: Mapping[str, object], made: Mapping[str, tuple[str, str, str]]) -> None:
    for name in dropped:
        op.execute(f"DROP TRIGGER {name}")
    for name, (write, when, then) in made.items():
        op.execute(f"CREATE TRIGGER {name} AFTER {write} WHEN {when} BEGIN {then}; END")


def upgrade() -> None:
    _replace(_task_triggers(_BY_ROLE) | _role_triggers(), _task_triggers(_BY_MARK))


def downgrade() -> None:
    _replace(_task_triggers(_BY_MARK), _task_triggers(_BY_ROLE) | _role_triggers())
