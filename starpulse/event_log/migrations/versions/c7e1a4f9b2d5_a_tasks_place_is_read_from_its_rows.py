"""A task's place is read from its machine rows, so nothing writes the columns that cached it.

`task_lanes` is each task's current board row, and a writer moves a lane by inserting into it. `task_phases` works out a
working task's phase, substate and skill flow from its rows and its kind's path. `working_lane` stores the lane working
tasks stand in, which triggers work out again after each write of the Board document or a policy. The milestone triggers
follow the board row, and the indexes that held `state_id` hold it no more.

The columns keep their values and the triggers that move a board row from `state_id`, so the release before still runs
on the upgraded store. A write leaves them stale, so the revision is marked: a rollback runs `downgrade`, which fills
them back from the rows. A later release drops them.

Revision ID: c7e1a4f9b2d5
Revises: c7e1a4d9b2f6
"""

from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from alembic.script import ScriptDirectory

revision: str = "c7e1a4f9b2d5"
down_revision: str | tuple[str, ...] | None = "c7e1a4d9b2f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_BOARD = "(SELECT id FROM machines WHERE name = 'board')"


def _lane(task: str) -> str:
    return f"(SELECT state_id FROM task_lanes WHERE task_id = {task})"


#: The states of the machines of name `{0}`'s active version that end a subject: those it rests in or marks final.
_ENDS = (
    "SELECT s.id FROM machine_active a CROSS JOIN machine_versions v ON v.id = a.machine_version_id"
    " CROSS JOIN json_each(v.document, '$.rests') r CROSS JOIN machine_states s ON s.machine_id = a.machine_id"
    " AND s.key = r.value WHERE a.machine_id = {0}"
    " UNION ALL SELECT s.id FROM machine_active a CROSS JOIN machine_versions v ON v.id = a.machine_version_id"
    " CROSS JOIN json_each(v.document, '$.states') j CROSS JOIN machine_states s ON s.machine_id = a.machine_id"
    " AND s.key = j.key WHERE a.machine_id = {0} AND json_extract(j.value, '$.final')"
)
#: Every link the machine of id `{0}` declares, in order, as `l` and the machine it opens as `c`.
_LINKS = (
    "FROM machine_active a CROSS JOIN machine_versions v ON v.id = a.machine_version_id"
    " CROSS JOIN json_each(v.document, '$.submachines') l"
    " CROSS JOIN machines c ON c.name = json_extract(l.value, '$.machine') AND c.id <> a.machine_id"
    " WHERE a.machine_id = {0}"
)
#: The role the policies that are on name `working` by; a store holding no policy names it as itself.
_WORKING_ROLE = (
    "coalesce((SELECT CASE WHEN count(r.key) = 0 THEN NULL ELSE max(CASE WHEN r.key = 'working' THEN r.value END) END"
    " FROM policies p JOIN policy_versions v ON v.id = (SELECT w.id FROM policy_versions w WHERE w.hash = p.hash AND"
    " w.policy_id = p.id LIMIT 1), json_each(v.document, '$.roles') r WHERE json_extract(v.document, '$.on')),"
    " CASE WHEN NOT EXISTS (SELECT 1 FROM policies) THEN 'working' END)"
)

#: The lane working tasks stand in: the first the Board declares with the working role that it does not rest in.
_WORKING_LANE = (
    "SELECT s.id FROM machine_active a CROSS JOIN machine_versions v ON v.id = a.machine_version_id"
    " CROSS JOIN json_each(v.document, '$.states') j CROSS JOIN machine_states s ON s.machine_id = a.machine_id"
    f" AND s.key = j.key WHERE a.machine_id = {_BOARD} AND json_extract(j.value, '$.role') = {_WORKING_ROLE}"
    " AND NOT EXISTS (SELECT 1 FROM json_each(v.document, '$.rests') r WHERE r.value = j.key) ORDER BY j.id LIMIT 1"
)

#: `working_lane` holds `_WORKING_LANE`'s answer, as no read can afford to parse each policy for it. These rewrite it
#: after each write of a row it is worked out from.
_STORE_WORKING = (
    "DELETE FROM working_lane; INSERT INTO working_lane (state_id)"
    f" SELECT lane FROM (SELECT ({_WORKING_LANE}) AS lane) WHERE lane IS NOT NULL;"
)
_WORKING_TRIGGERS = {
    f"tg_{table}_{write.split()[0].lower()}_stores_working_lane": f"AFTER {write} ON {table}"
    for table, writes in (
        ("machine_active", ("INSERT", "UPDATE", "DELETE")),
        ("machine_states", ("INSERT", "UPDATE OF key")),
        ("policies", ("INSERT", "UPDATE", "DELETE")),
        ("policy_versions", ("INSERT", "DELETE")),
    )
    for write in writes
}

_VIEWS = {
    "task_lanes": (
        "SELECT task_id, state_id, entered_on FROM machine_tasks"
        f" WHERE machine_id = {_BOARD} AND task_id IS NOT NULL AND left_on IS NULL"
    ),
    # the machine a working task's phases are states of: the first the Board links that is active
    "phase_machine": (
        f"SELECT c.id {_LINKS.format(_BOARD)} AND c.id IN (SELECT machine_id FROM machine_active) ORDER BY l.key LIMIT 1"
    ),
    # a working task's phase is its newest step machine's link, else its phase machine's row, else its path's first;
    # a phase machine that finished before this stay in the lane chooses among no step machines
    "task_phases": (
        "WITH held AS (SELECT t.id AS task_id, t.kind, m.id AS machine_id, r.state_id AS row_state,"
        f" CASE WHEN r.active_on < t.entered_on AND r.state_id IN ({_ENDS.format('m.id')}) THEN NULL"
        " ELSE r.state_id END AS stands"
        f" FROM task_lanes l JOIN tasks t ON t.id = l.task_id AND l.state_id = (SELECT state_id FROM working_lane)"
        " CROSS JOIN phase_machine m"
        " LEFT JOIN machine_tasks r ON r.machine_id = m.id AND r.task_id = t.id),"
        " chosen AS (SELECT held.*, (SELECT json_array(c.id, s.id) FROM machine_active a"
        " CROSS JOIN machine_versions v ON v.id = a.machine_version_id"
        " CROSS JOIN json_each(v.document, '$.submachines') l"
        " CROSS JOIN machine_states s ON s.machine_id = a.machine_id AND s.key = json_extract(l.value, '$.state')"
        " CROSS JOIN machines cm ON cm.name = json_extract(l.value, '$.machine') AND cm.id <> a.machine_id"
        " CROSS JOIN machine_tasks c ON c.machine_id = cm.id AND c.task_id = held.task_id"
        " WHERE a.machine_id = held.machine_id AND cm.id IN (SELECT machine_id FROM machine_active)"
        " AND (held.stands IS NULL OR s.id = held.stands)"
        " ORDER BY c.active_on DESC, l.key LIMIT 1) AS child FROM held)"
        " SELECT chosen.task_id, coalesce(chosen.child ->> 1, chosen.row_state,"
        " (SELECT s.id FROM task_kinds k JOIN task_kind_paths p ON p.kind_id = k.id"
        " JOIN machine_states s ON s.machine_id = chosen.machine_id AND s.key = p.phase"
        ' WHERE k."key" = chosen.kind ORDER BY p.position LIMIT 1)) AS phase_id,'
        " sub.state_id AS substate_id, sub.machine_id AS skill_id"
        " FROM chosen LEFT JOIN machine_tasks sub ON sub.id = chosen.child ->> 0"
    ),
}

#: The board row of the task an insert into `task_lanes` names: made where it has none, moved or taken up again where its
#: lane changed and left where it names no state.
_STEP = (
    "json_object('state', (SELECT key FROM machine_states WHERE id = new.state_id), 'event', 'to_' ||"
    " (SELECT key FROM machine_states WHERE id = new.state_id), 'at', unixepoch(new.entered_on, 'subsec'), 'id', NULL)"
)
_VERSION = f"(SELECT machine_version_id FROM machine_active WHERE machine_id = {_BOARD})"
_UUID = (
    "lower(hex(randomblob(4)) || '-' || hex(randomblob(2)) || '-4' || substr(hex(randomblob(2)), 2) || '-a' ||"
    " substr(hex(randomblob(2)), 2) || '-' || hex(randomblob(6)))"
)
_WRITE_LANE = (
    "CREATE TRIGGER tg_task_lanes_write INSTEAD OF INSERT ON task_lanes BEGIN"
    f" UPDATE machine_tasks SET state_id = new.state_id, machine_version_id = {_VERSION}, steps = steps + 1,"
    " trail = json_insert(CASE WHEN json_array_length(trail) >= 12 THEN json_remove(trail, '$[0]') ELSE trail END,"
    f" '$[#]', {_STEP}), active_on = new.entered_on, entered_on = new.entered_on,"
    " left_on = NULL"
    f" WHERE task_id = new.task_id AND machine_id = {_BOARD} AND new.state_id IS NOT NULL"
    " AND (state_id <> new.state_id OR left_on IS NOT NULL);"
    " INSERT INTO machine_tasks (id, machine_id, state_id, machine_version_id, steps, trail, active_on, entered_on,"
    f" subject_kind, task_id) SELECT {_UUID}, {_BOARD}, new.state_id, {_VERSION}, 1, json_array({_STEP}),"
    " new.entered_on, new.entered_on, 'task', new.task_id WHERE new.state_id IS NOT NULL"
    f" AND NOT EXISTS (SELECT 1 FROM machine_tasks WHERE task_id = new.task_id AND machine_id = {_BOARD});"
    " UPDATE machine_tasks SET left_on = new.entered_on WHERE new.state_id IS NULL AND task_id = new.task_id"
    f" AND machine_id = {_BOARD} AND left_on IS NULL;"
    " END"
)

#: As each activation stores them.
_END_IDS = "SELECT id FROM board_ends"


def _ended(archived: str, state: str) -> str:
    return f"({archived} IS NOT NULL OR coalesce({state} IN ({_END_IDS}), 0))"


def _close(at: str, which: str) -> str:
    """Close each milestone `which` picks at the time `at`, once it holds a task and none that is open."""
    return (
        f"UPDATE milestones SET closed_on = {at} WHERE {which} AND closed_on IS NULL"
        " AND EXISTS (SELECT 1 FROM tasks WHERE milestone_id = milestones.id)"
        " AND NOT EXISTS (SELECT 1 FROM tasks AS held WHERE held.milestone_id = milestones.id"
        f" AND NOT {_ended('held.archived_on', _lane('held.id'))})"
    )


def _opened(which: str) -> str:
    return f"UPDATE milestones SET closed_on = NULL WHERE {which} AND closed_on IS NOT NULL"


def _milestone_triggers() -> dict[str, tuple[str, str, str]]:
    """Each trigger that keeps `milestones.closed_on`: the write it follows, its condition and what it does."""
    board = f"new.task_id IS NOT NULL AND new.machine_id = {_BOARD}"
    archived = "(SELECT archived_on FROM tasks WHERE id = new.task_id)"
    of_row = "id = (SELECT milestone_id FROM tasks WHERE id = new.task_id)"
    at = "(SELECT updated_on FROM tasks WHERE id = new.task_id)"
    new_row, old_row = (_ended(archived, f"{row}.state_id") for row in ("new", "old"))
    new, old = (_ended(f"{row}.archived_on", _lane(f"{row}.id")) for row in ("NEW", "OLD"))
    moved = "OLD.milestone_id IS NOT NEW.milestone_id"
    written = "UPDATE OF archived_on, milestone_id ON tasks"
    return {
        "tg_board_row_insert_opens_milestone": (
            "INSERT ON machine_tasks",
            f"{board} AND NOT {new_row}",
            _opened(of_row),
        ),
        "tg_board_row_insert_closes_milestone": (
            "INSERT ON machine_tasks",
            f"{board} AND {new_row}",
            _close(at, of_row),
        ),
        "tg_board_row_update_opens_milestone": (
            "UPDATE OF state_id ON machine_tasks",
            f"{board} AND NOT {new_row}",
            _opened(of_row),
        ),
        "tg_board_row_update_closes_milestone": (
            "UPDATE OF state_id ON machine_tasks",
            f"{board} AND {new_row} AND NOT {old_row}",
            _close(at, of_row),
        ),
        "tg_tasks_update_opens_milestone": (written, f"NOT {new}", _opened("id = NEW.milestone_id")),
        "tg_tasks_update_closes_milestone": (
            written,
            f"{new} AND (NOT {old} OR {moved})",
            _close("NEW.updated_on", "id = NEW.milestone_id"),
        ),
        "tg_tasks_leaving_closes_milestone": (
            written,
            f"{moved} AND NOT {old}",
            _close("NEW.updated_on", "id = OLD.milestone_id"),
        ),
    }


def _earlier(name: str):
    """The module of the revision `name`, whose objects this one replaces."""
    return ScriptDirectory(str(Path(__file__).parents[1])).get_revision(name).module


_MARKED_BY = "b3e8d5a1c9f2"
_ENDS_STORED_BY = "e5b9c3a7d1f4"
_PHASE_COLUMNS = ("phase_id", "substate_id", "skill_id")
_LIVE = "archived_on IS NULL"
_ARCHIVED = "archived_on IS NOT NULL"
#: Each index that held `state_id`, as its columns and condition, and what stands in for it without the column.
_OLD_INDEXES = {
    "ix_tasks_live_state": (("state_id", "key"), _LIVE),
    "ix_tasks_milestone": (("milestone_id", "state_id", "archived_on"), "milestone_id IS NOT NULL"),
    "ix_tasks_entered": (("entered_on", "state_id"), None),
    "ix_tasks_live_set": (("archived_on", "state_id", "updated_on"), _LIVE),
    "ix_tasks_archived_updated": (
        ("updated_on DESC", "key", "labels", "title", "state_id", "entered_on", "archived_on", "completed_on"),
        _ARCHIVED,
    ),
}
#: `id` is the UUID each one reaches the board row by.
_NEW_INDEXES = {
    "ix_tasks_milestone": (("milestone_id", "id", "archived_on"), "milestone_id IS NOT NULL"),
    "ix_tasks_entered": (("entered_on", "id"), None),
    "ix_tasks_live_set": (("updated_on", "id"), _LIVE),
    "ix_tasks_archived_updated": (
        ("updated_on DESC", "key", "labels", "title", "id", "entered_on", "archived_on", "completed_on"),
        _ARCHIVED,
    ),
}


def _index(name: str, columns: Sequence[str], where: str | None) -> None:
    listed = ", ".join(f'"{column.removesuffix(" DESC")}"' + " DESC" * column.endswith(" DESC") for column in columns)
    op.execute(f"CREATE INDEX {name} ON tasks ({listed})" + (f" WHERE {where}" if where else ""))


def _create(triggers: dict[str, tuple[str, str, str]]) -> None:
    for name, (write, when, then) in triggers.items():
        op.execute(f"CREATE TRIGGER {name} AFTER {write} WHEN {when} BEGIN {then}; END")


def upgrade() -> None:
    marked = _earlier(_MARKED_BY)
    # the columns and the triggers that place a board row from `state_id` stay: the release before still writes it
    for name in marked._task_triggers(marked._BY_MARK):
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    for name in _OLD_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    op.create_table("working_lane", sa.Column("state_id", sa.String(36), primary_key=True))
    for statement in filter(str.strip, _STORE_WORKING.split(";")):
        op.execute(statement)
    for name, event in _WORKING_TRIGGERS.items():
        op.execute(f"CREATE TRIGGER {name} {event} BEGIN {_STORE_WORKING} END")
    for name, query in _VIEWS.items():
        op.execute(f"CREATE VIEW {name} AS {query}")
    op.execute(_WRITE_LANE)
    for name, (columns, where) in _NEW_INDEXES.items():
        _index(name, columns, where)
    _create(_milestone_triggers())


def downgrade() -> None:
    db = op.get_bind()
    db.execute(sa.text(f"UPDATE tasks SET state_id = {_lane('tasks.id')}"))
    # an archived task keeps its phase columns: its lane is no longer the one they are worked out in
    db.execute(
        sa.text(
            f"UPDATE tasks SET ({', '.join(_PHASE_COLUMNS)}) = "
            f"(SELECT {', '.join(_PHASE_COLUMNS)} FROM (SELECT 1) LEFT JOIN task_phases ON task_id = tasks.id)"
            " WHERE archived_on IS NULL"
        )
    )
    for name in (*_milestone_triggers(), *_WORKING_TRIGGERS, "tg_task_lanes_write"):
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    for name in reversed(_VIEWS):
        op.execute(f"DROP VIEW {name}")
    op.drop_table("working_lane")
    for name in _NEW_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    for name, (columns, where) in _OLD_INDEXES.items():
        _index(name, columns, where)
    marked = _earlier(_MARKED_BY)
    _create(marked._task_triggers(marked._BY_MARK))
    stored = _earlier(_ENDS_STORED_BY)  # which has them read the ends it stores
    stored._point_triggers(stored._PARSED, stored._STORED)
