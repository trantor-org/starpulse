"""Give every task's lane a board row of `machine_tasks`, and mark the rows a task has left.

A row is current while `left_on` is null. A linked step machine's row is current only while its parent's row is current
and in the state that opened it, which `parent_state_id` records; the parent's `submachines` declare which states open
it. A machine with no active version has no current row, but for the rows StarPulse writes with no machine document: the
board's, the harness's and CI's. No row is deleted: the release before reads them until it reloads.

Revision ID: e6c2a9f4b1d7
Revises: e2b9c5f1a7d4
"""

import json
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from itertools import groupby

import sqlalchemy as sa
from alembic import op

revision: str = "e6c2a9f4b1d7"
down_revision: str | tuple[str, ...] | None = "e2b9c5f1a7d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The machines StarPulse places tasks on with no machine document to activate.
_UNDRAWN = ("harness", "ci")
_BOARD = "board"
_TRAIL = 12

#: Every link an active version declares to another machine: `a` the parent, `c` the child, `l` the link. `CROSS JOIN`
#: holds this order, as SQLite otherwise parses every document once a machine.
_LINKS = (
    "machine_active a CROSS JOIN machine_versions v ON v.id = a.machine_version_id"
    " CROSS JOIN json_each(v.document, '$.submachines') l"
    " CROSS JOIN machines c ON c.name = json_extract(l.value, '$.machine') AND c.id <> a.machine_id"
)
_LINKED = f"SELECT c.id FROM {_LINKS}"
#: Each `(child machine, parent state)` that opens the child.
_OPENS = (
    f"SELECT c.id, s.id FROM {_LINKS} CROSS JOIN machine_states s ON s.machine_id = a.machine_id"
    " AND s.key = json_extract(l.value, '$.state')"
)


def _removed(machine: str) -> str:
    """Whether the machine of id `machine` is removed: no active version, and not one StarPulse places on by itself."""
    return (
        f"({machine} NOT IN (SELECT machine_id FROM machine_active) AND {machine} NOT IN (SELECT id FROM machines"
        f" WHERE name IN ('{_BOARD}', {', '.join(map(repr, _UNDRAWN))})))"
    )


def _opener(order: str, among: str = "") -> str:
    """The state of a row of the same task that opens the row being updated, the first by `order`."""
    return (
        f"(SELECT p.state_id FROM machine_tasks p WHERE p.task_id = machine_tasks.task_id{among}"
        f" AND (machine_tasks.machine_id, p.state_id) IN ({_OPENS}) ORDER BY {order} LIMIT 1)"
    )


def _unopened(rows: str) -> str:
    """Leave each of `rows` that is of a removed machine, or is a linked task row nothing opened."""
    return (
        f"UPDATE machine_tasks SET left_on = active_on WHERE {rows} AND left_on IS NULL AND ({_removed('machine_id')}"
        f" OR (task_id IS NOT NULL AND parent_state_id IS NULL AND machine_id IN ({_LINKED})));"
    )


def _settle(rows: str, at: str) -> str:
    """Of `rows` that a parent state opened, make current those a chain of current rows holds, however deep, and leave
    the others at `at`; a finished one that was left stays left."""
    return (
        "UPDATE machine_tasks SET left_on = CASE WHEN id IN (WITH RECURSIVE held(id, task_id, state_id) AS ("
        f"SELECT id, task_id, state_id FROM machine_tasks WHERE {rows} AND parent_state_id IS NULL AND left_on IS NULL"
        " UNION SELECT c.id, c.task_id, c.state_id FROM held p JOIN machine_tasks c ON c.task_id = p.task_id"
        f" AND c.parent_state_id = p.state_id WHERE NOT {_removed('c.machine_id')} AND (c.left_on IS NULL OR NOT EXISTS"
        " (SELECT 1 FROM machine_states s WHERE s.id = c.state_id AND s.role = 'final'))) SELECT id FROM held)"
        f" THEN NULL ELSE coalesce(left_on, {at}) END WHERE {rows} AND parent_state_id IS NOT NULL;"
    )


def _epoch(stored: str) -> float:
    return datetime.fromisoformat(stored).replace(tzinfo=UTC).timestamp()


def _stored(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d %H:%M:%S.%f")


def _add_columns(db: sa.Connection) -> None:
    """Rebuild the table, as SQLite adds a deferred foreign key only with its table, and restore the indexes on an
    expression, which a rebuild does not carry."""
    if "left_on" in {column["name"] for column in sa.inspect(db).get_columns("machine_tasks")}:
        return
    indexes = db.exec_driver_sql(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'machine_tasks' AND sql IS NOT NULL"
    ).fetchall()
    with op.batch_alter_table("machine_tasks", recreate="always") as batch:
        batch.add_column(sa.Column("left_on", sa.DateTime))
        batch.add_column(sa.Column("entered_on", sa.DateTime))
        batch.add_column(sa.Column("parent_state_id", sa.String(36)))
        batch.create_foreign_key(
            "fk_machine_tasks_parent_state",
            "machine_states",
            ["parent_state_id"],
            ["id"],
            deferrable=True,
            initially="DEFERRED",
        )
    held = {name for (name,) in db.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'index'")}
    for name, statement in indexes:
        if name not in held:
            db.exec_driver_sql(statement)


def _board_rows(db: sa.Connection) -> None:
    events = db.exec_driver_sql(
        "SELECT e.task_id, s.key, e.event, e.occurred_on FROM machine_events e"
        " JOIN machines m ON m.id = e.machine_id AND m.name = ?"
        " JOIN machine_states s ON s.id = e.state_id"
        " WHERE e.task_id IS NOT NULL ORDER BY e.task_id, e.seq",
        (_BOARD,),
    )
    trails = {task: list(steps) for task, steps in groupby(events, key=lambda row: row[0])}
    tasks = db.exec_driver_sql(
        "SELECT t.id, t.state_id, s.machine_id, t.entered_on, a.machine_version_id FROM tasks t"
        " JOIN machine_states s ON s.id = t.state_id"
        " JOIN machines m ON m.id = s.machine_id AND m.name = ?"
        " LEFT JOIN machine_active a ON a.machine_id = s.machine_id"
        " WHERE NOT EXISTS (SELECT 1 FROM machine_tasks r WHERE r.machine_id = s.machine_id AND r.task_id = t.id)",
        (_BOARD,),
    ).fetchall()
    rows = []
    for task, state, machine, entered, version in tasks:
        steps = trails.get(task, [])
        # every step names its `id`, which readers expect even when no subject has one
        trail = [{"state": key, "event": event, "at": _epoch(at), "id": None} for _, key, event, at in steps[-_TRAIL:]]
        active = steps[-1][3] if steps else entered
        rows.append((str(uuid.uuid7()), machine, state, version, len(steps), json.dumps(trail), active, task, entered))
    if rows:
        db.exec_driver_sql(
            "INSERT INTO machine_tasks (id, machine_id, state_id, machine_version_id, steps, trail, active_on,"
            " subject_kind, task_id, entered_on) VALUES (?, ?, ?, ?, ?, ?, ?, 'task', ?, ?)",
            rows,
        )


def _entered(trail: list[dict], active: str) -> str:
    """When the newest run of steps in one state began."""
    if not trail:
        return active
    first = trail[-1]
    for step in reversed(trail):
        if step["state"] != first["state"]:
            break
        first = step
    return _stored(first["at"])


def _links(db: sa.Connection) -> dict[str, dict[str, set[str]]]:
    """The parent states that open each linked machine, by child name and then parent name."""
    found: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    links = db.exec_driver_sql(
        f"SELECT c.name, m.name, json_extract(l.value, '$.state') FROM {_LINKS} JOIN machines m ON m.id = a.machine_id"
    )
    for child, parent, state in links:
        found[child][parent].add(state)
    return found


def _record_openers(db: sa.Connection) -> None:
    """Record on each stored linked row the parent state it last stepped in, where that state opens it; of several such
    parents, one still in that state."""
    keys = {
        (machine, key): state
        for state, machine, key in db.exec_driver_sql(
            "SELECT s.id, m.name, s.key FROM machine_states s JOIN machines m ON m.id = s.machine_id"
        )
    }
    openers: dict[str, tuple[bool, str] | None] = {}
    for child, parents in _links(db).items():
        for parent, states in parents.items():
            rows = db.exec_driver_sql(
                "SELECT c.id, c.active_on, c.trail, p.trail, s.key FROM machine_tasks c"
                " JOIN machines cm ON cm.id = c.machine_id AND cm.name = ?"
                " LEFT JOIN (machine_tasks p JOIN machines pm ON pm.id = p.machine_id AND pm.name = ?"
                "   JOIN machine_states s ON s.id = p.state_id) ON p.task_id = c.task_id"
                " WHERE c.task_id IS NOT NULL",
                (child, parent),
            ).fetchall()
            for row, active, own, trail, state in rows:
                steps = json.loads(trail or "[]")
                taken = json.loads(own)
                last = taken[-1]["at"] if taken else _epoch(active)
                # the parent's state when the child last stepped; its trail may be cut short of that
                opened = next(
                    (step["state"] for step in reversed(steps) if step["at"] <= last),
                    steps[0]["state"] if steps else state,
                )
                openers.setdefault(row, None)
                if opened in states and (parent, opened) in keys:
                    found = (opened == state, keys[(parent, opened)])
                    openers[row] = max(openers[row] or found, found)
    if openers:
        db.exec_driver_sql(
            "UPDATE machine_tasks SET parent_state_id = ? WHERE id = ?",
            [(opener[1] if opener else None, row) for row, opener in openers.items()],
        )


#: The board row of the task `new` is, made where it has none and moved where its lane changed.
_STEP = (
    "json_object('state', (SELECT key FROM machine_states WHERE id = new.state_id), 'event', 'to_' ||"
    " (SELECT key FROM machine_states WHERE id = new.state_id), 'at', unixepoch(new.entered_on, 'subsec'), 'id', NULL)"
)
_BOARD_OF = "(SELECT machine_id FROM machine_states WHERE id = new.state_id)"
_VERSION_OF = f"(SELECT machine_version_id FROM machine_active WHERE machine_id = {_BOARD_OF})"
_UUID = (
    "lower(hex(randomblob(4)) || '-' || hex(randomblob(2)) || '-4' || substr(hex(randomblob(2)), 2) || '-a' ||"
    " substr(hex(randomblob(2)), 2) || '-' || hex(randomblob(6)))"
)
_INSERT_BOARD_ROW = (
    "INSERT INTO machine_tasks (id, machine_id, state_id, machine_version_id, steps, trail, active_on, entered_on,"
    f" subject_kind, task_id) SELECT {_UUID}, {_BOARD_OF}, new.state_id, {_VERSION_OF}, 1, json_array({_STEP}),"
    " new.entered_on, new.entered_on, 'task', new.id"
    f" WHERE EXISTS (SELECT 1 FROM machines WHERE id = {_BOARD_OF} AND name = '{_BOARD}')"
    f" AND NOT EXISTS (SELECT 1 FROM machine_tasks WHERE task_id = new.id AND machine_id = {_BOARD_OF});"
)
_MOVE_BOARD_ROW = (
    f"UPDATE machine_tasks SET state_id = new.state_id, machine_version_id = {_VERSION_OF}, steps = steps + 1,"
    f" trail = json_insert(CASE WHEN json_array_length(trail) >= {_TRAIL} THEN json_remove(trail, '$[0]')"
    " ELSE trail END,"
    f" '$[#]', {_STEP}), active_on = new.entered_on, entered_on = new.entered_on"
    f" WHERE task_id = new.id AND machine_id = {_BOARD_OF} AND state_id <> new.state_id;"
)
_DATE = "UPDATE machine_tasks SET entered_on = active_on WHERE id = new.id AND entered_on IS NULL;"
#: The row written takes the current parent state that opens it, keeping the one it names where that one does; with none
#: current, it keeps the one it names where a link still declares it.
_PLACE_ROW = (
    "UPDATE machine_tasks SET parent_state_id = coalesce("
    f"{_opener('p.state_id IS NOT machine_tasks.parent_state_id, p.entered_on DESC', ' AND p.left_on IS NULL')},"
    f" CASE WHEN (machine_id, parent_state_id) IN ({_OPENS}) THEN parent_state_id END) WHERE id = new.id;"
)
_WRITTEN = f"{_DATE} {_PLACE_ROW} {_unopened('id = new.id')} {_settle('task_id = new.task_id', 'new.active_on')}"
#: Rows join a task one at a time, a child maybe before its parent, so each one places all of the task's linked rows
#: afresh and the last leaves them right.
_ADOPTED = (
    f"{_DATE} UPDATE machine_tasks SET parent_state_id = {_opener('p.left_on IS NOT NULL, p.entered_on DESC')}"
    f" WHERE task_id = new.task_id AND machine_id IN ({_LINKED});"
    " UPDATE machine_tasks SET left_on = CASE WHEN parent_state_id IS NULL THEN active_on END"
    f" WHERE task_id = new.task_id AND machine_id IN ({_LINKED});"
    f" {_unopened('id = new.id')} {_settle('task_id = new.task_id', 'new.active_on')}"
)
_RETIRED = f"{_unopened('machine_id = old.machine_id')} " + _settle(
    "task_id IN (SELECT task_id FROM machine_tasks WHERE machine_id = old.machine_id)", "active_on"
)


def _children(version: str) -> str:
    """The machines the version of id `version` links."""
    return (
        "SELECT c.id FROM machine_versions v CROSS JOIN json_each(v.document, '$.submachines') l CROSS JOIN machines c"
        f" ON c.name = json_extract(l.value, '$.machine') AND c.id <> v.machine_id WHERE v.id = {version}"
    )


def _activated(linked: str, revived: str) -> str:
    """Place the current rows of the machines `linked` picks that no parent opened, then settle the tasks holding a row
    `revived` picks: a version may newly link a machine, and a machine activated again takes back its opened rows."""
    rows = f"task_id IS NOT NULL AND parent_state_id IS NULL AND left_on IS NULL AND {linked}"
    return (
        f"UPDATE machine_tasks SET parent_state_id = {_opener('p.entered_on DESC', ' AND p.left_on IS NULL')}"
        f" WHERE {rows}; {_unopened(rows)} "
        + _settle(f"task_id IN (SELECT task_id FROM machine_tasks WHERE {revived})", "active_on")
    )


_FIRST = f"machine_id IN ({_children('new.machine_version_id')})"
_ADDED = f"{_FIRST} AND machine_id NOT IN ({_children('old.machine_version_id')})"
#: Triggers, as every writer of a task's lane, of a machine row and of an active version must keep the rows current,
#: the release before this one included.
_TRIGGERS = {
    "tg_tasks_insert_places_board_row": (
        f"AFTER INSERT ON tasks WHEN new.state_id IS NOT NULL BEGIN {_INSERT_BOARD_ROW} END"
    ),
    "tg_tasks_update_moves_board_row": (
        "AFTER UPDATE OF state_id ON tasks WHEN new.state_id IS NOT NULL AND new.state_id IS NOT old.state_id"
        f" BEGIN {_MOVE_BOARD_ROW} {_INSERT_BOARD_ROW} END"
    ),
    "tg_machine_tasks_insert_settles": f"AFTER INSERT ON machine_tasks BEGIN {_WRITTEN} END",
    "tg_machine_tasks_update_settles": f"AFTER UPDATE OF state_id ON machine_tasks BEGIN {_WRITTEN} END",
    "tg_machine_tasks_adoption_places": (
        "AFTER UPDATE OF task_id ON machine_tasks WHEN new.task_id IS NOT NULL AND new.task_id IS NOT old.task_id"
        f" BEGIN {_ADOPTED} END"
    ),
    "tg_machine_active_delete_leaves": f"AFTER DELETE ON machine_active BEGIN {_RETIRED} END",
    "tg_machine_active_insert_places": (
        f"AFTER INSERT ON machine_active BEGIN {_activated(_FIRST, f'machine_id = new.machine_id OR {_FIRST}')} END"
    ),
    "tg_machine_active_update_places": (
        "AFTER UPDATE OF machine_version_id ON machine_active WHEN new.machine_version_id IS NOT old.machine_version_id"
        f" BEGIN {_activated(_ADDED, _ADDED)} END"
    ),
}


def upgrade() -> None:
    db = op.get_bind()
    _add_columns(db)
    _board_rows(db)
    undated = db.exec_driver_sql("SELECT id, trail, active_on FROM machine_tasks WHERE entered_on IS NULL").fetchall()
    if undated:
        db.exec_driver_sql(
            "UPDATE machine_tasks SET entered_on = ? WHERE id = ?",
            [(_entered(json.loads(trail), active), row) for row, trail, active in undated],
        )
    _record_openers(db)
    db.exec_driver_sql(_unopened("1"))
    db.exec_driver_sql(_settle("task_id IS NOT NULL", "active_on"))
    op.create_index(
        "ix_machine_tasks_current",
        "machine_tasks",
        ["machine_id", "state_id", "task_id"],
        sqlite_where=sa.text("left_on IS NULL"),
        if_not_exists=True,
    )
    for name, body in _TRIGGERS.items():
        db.exec_driver_sql(f"CREATE TRIGGER IF NOT EXISTS {name} {body}")


def downgrade() -> None:
    """Drop the triggers, which would stop an earlier downgrade rebuilding a table they name, and the board rows, which
    the release before keeps no current. Leave the columns, which it does not read."""
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.get_bind().exec_driver_sql(
        "DELETE FROM machine_tasks WHERE machine_id IN (SELECT id FROM machines WHERE name = ?)", (_BOARD,)
    )
