"""The read model's hot reads as fixed SQL, run by `Connection.exec_driver_sql` (`fixed_sql`), so a cold worker's first
request builds and compiles no statement.

The tests run each card read beside the SQLAlchemy statement it replaced, on a seeded store: the same rows, the same
indexes.
"""

import hashlib
from collections import namedtuple
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any

from pydantic_core import from_json, to_json
from sqlalchemy import JSON, Boolean, ColumnElement

from starpulse.contracts.requests.filters import Term
from starpulse.contracts.sessions.harness import ADAPTERS
from starpulse.contracts.tasks.tiers import DEFAULT_TIER, OVERRIDE
from starpulse.contracts.values.pull_values import TaskLinkRole
from starpulse.contracts.values.state_values import Role
from starpulse.contracts.values.store_values import SessionState
from starpulse.contracts.values.task_values import CriteriaKind, Gate, TierName
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.readmodel.queries import (
    CARD,
    claimed_sql,
    dependency_keys,
    dependency_marks,
    dependency_needs,
    holder_sql,
    session_id_sql,
    start_criteria,
)
from starpulse.event_log.readmodel.rows import ARCHIVED_SQL
from starpulse.event_log.readmodel.tables import (
    criteria,
    lane_of,
    lanes,
    machine_tasks,
    phases,
    placed,
    task_relations,
    task_waits,
    tasks,
    wait_criteria,
)
from starpulse.event_log.schema.tables import (
    BOARD_MACHINE,
    RUN_TRAIL_MACHINES,
    SESSION_LINKED,
    UtcDateTime,
    epoch_sql,
    iso_epoch_sql,
    iso_sql,
    machine_events,
    session_tasks,
    stored,
    task_links,
)
from starpulse.event_log.store.board_tables import TASK_MACHINE, machine_states, machines
from starpulse.event_log.store.state_rows import END_STATE_IDS

#: A card's selection: each field's response key, name and, for an object or a list of them, its own selection.
Shape = tuple[tuple[str, str, "Shape | None"], ...]

_T = f'"{tasks.name}"'
_STATES = f'"{machine_states.name}"'
_LINK_ROLES = ", ".join(f"'{role}'" for role in TaskLinkRole)


def _state_id(key: str) -> str:
    """The id of the Board machine's state whose key the parameter `key` binds, null when it names none."""
    return (
        f'(SELECT s."id" FROM {_STATES} AS s JOIN "{machines.name}" AS m ON m."id" = s."machine_id" '
        f'WHERE m."name" = +:machine AND s."key" = +:{key})'
    )


def _key_of(column: str) -> str:
    """The key of the state whose id `column` holds, null when it holds none."""
    return f'(SELECT s."key" FROM {_STATES} AS s WHERE s."id" = {column})'


def _label_of(column: str) -> str:
    """The label of the state whose id `column` holds, empty when it holds none."""
    return f'coalesce((SELECT s."label" FROM {_STATES} AS s WHERE s."id" = {column}), \'\')'


def _skill_of(column: str) -> str:
    """The name of the machine whose id `column` holds, null when it holds none."""
    return f'(SELECT m."name" FROM "{machines.name}" AS m WHERE m."id" = {column})'


_DONE = _state_id(Role.DONE)


def done_params(done: str) -> dict[str, str]:
    """The parameters of the SQL that names the done state (`_DONE`)."""
    return {"done": done, "machine": TASK_MACHINE}


def _column(field: str, table: str = _T) -> str:
    """The stored column of the Task model's `field`, of the tasks table or the alias `table`; the recorded holder,
    which no column stores, as its session row names it, and its place, as its machine rows hold it."""
    if field == "assignee":
        return claimed_sql(table)
    if field == "state_id":
        return lane_of(f'{table}."id"')
    if field in ("phase_id", "substate_id", "skill_id"):
        return placed(field, f'{table}."id"')
    return f'{table}."{tasks.c[field].name}"'


#: Whether the Task has ended: archived, or in a state its machine marks as an end. The `ended` filter, `finished`
#: and the dependency test read this.
_ENDED = f"({_column('archived_on')} IS NOT NULL OR coalesce({_column('state_id')} IN ({END_STATE_IDS}), 0))"
#: Whether the Task is unarchived, `queries.unarchived`. SQLite's counts say most Tasks are, so left alone it scans the
#: table; `unlikely` keeps it on the partial indexes, which reject a finished Task without reading its row.
_UNARCHIVED = f"unlikely({_column('archived_on')} IS NULL)"
#: Whether the Task is open, `_ENDED` turned over: `queries.is_open`.
_OPEN = f"{_UNARCHIVED} AND NOT coalesce({_column('state_id')} IN ({END_STATE_IDS}), 0)"
#: `_ENDED` of the Task a dependency names, joined as `target`.
_TARGET_ENDED = (
    f'(target."archived_on" IS NOT NULL OR coalesce({_column("state_id", "target")} IN ({END_STATE_IDS}), 0))'
)


def _named(field: str) -> str:
    """`_column`, selected under the field's name; a milestone as the key its id names, empty when the Task names none."""
    if field == "archived":
        return f'{ARCHIVED_SQL} AS "archived"'
    if field == "milestone":
        return f"coalesce({_milestone_key()}, '') AS \"milestone\""
    if field == "assignee":  # the live holder: a session that replaced the claimed one may not have claimed the Task
        return f'{holder_sql(_T)} AS "assignee"'
    if field in ("state_key", "previous_key"):
        return f'{_key_of(_column(field.replace("_key", "_id")))} AS "{field}"'
    if field in ("state", "previous"):
        return f'{_label_of(_column(field + "_id"))} AS "{field}"'
    if field in ("phase", "substate"):
        return f'{_key_of(_column(field + "_id"))} AS "{field}"'
    if field == "skill":
        return f'{_skill_of(_column("skill_id"))} AS "skill"'
    if field == "dependencies":
        return f'{dependency_keys(_column("uuid"))} AS "dependencies"'
    if field == "dependency_kinds":
        return f'{dependency_marks(_column("uuid"))} AS "dependency_kinds"'
    if field == "dependency_needs":
        return f'{dependency_needs(_column("uuid"))} AS "dependency_needs"'
    if field == "start_criteria":
        return f'{start_criteria(_column("uuid"), _column("start_criteria"))} AS "start_criteria"'
    return f'{_column(field)} AS "{field}"'


def _q(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


#: Whether the Task has no dependency still running: each one is a Task some row holds (a foreign key), so one that is
#: neither archived nor ended blocks it.
_UNBLOCKED = (
    f'NOT EXISTS (SELECT 1 FROM "{task_waits.name}" JOIN {_T} AS target ON target."id" = "{task_waits.name}"."depends_on_task_id" '
    f'WHERE "{task_waits.name}"."task_id" = {_column("uuid")} AND target."archived_on" IS NULL AND NOT coalesce({_column("state_id", "target")} IN ({END_STATE_IDS}), 0))'
)


def _in_lanes(states: str) -> str:
    """Whether the Task's board row is in a state the SQL `states` answers, asked as one set read from those rows: what a
    scan asks, since reading each Task's lane costs it a query. A read of named Tasks reads their lanes instead."""
    return f'{_column("uuid")} IN (SELECT "task_id" FROM {lanes.name} WHERE "state_id" IN {states})'


#: `_ENDED` as a scan asks it.
_ENDED_AMONG_ALL = f"({_column('archived_on')} IS NOT NULL OR {_in_lanes(f'({END_STATE_IDS})')})"
#: `_OPEN` as a scan asks it: from the board rows in states that end no Task, so it costs the open Tasks alone, however
#: many have finished. A Task holds a board row from its create. `CROSS JOIN` has each state seek its rows: asked as
#: `state_id IN`, the planner's counts make it walk every row.
_OPEN_AMONG_ALL = (
    f'{_UNARCHIVED} AND {_column("uuid")} IN (SELECT r."task_id" FROM "{machine_states.name}" AS s '
    f'CROSS JOIN {lanes.name} AS r ON r."state_id" = s."id" WHERE s."id" NOT IN ({END_STATE_IDS}))'
)
#: The live Tasks: unarchived, and either outside the done lanes or changed at or after the bound `since`. A scan asks it
#: of each Task too: the set of Done Tasks would gather the archived ones, which this never reads.
_LIVE = f'{_UNARCHIVED} AND ({_T}."updated_on" >= :since OR ({_column("state_id")} IS NOT {_DONE}))'

_READY = f"SELECT {_column('id')} FROM {_T} WHERE {_OPEN} AND {_in_lanes(f'({_state_id("state")})')} AND {_UNBLOCKED}"
_READY_ONE = f"{_READY} AND {_column('id')} = :only ORDER BY {_column('id')}"
_READY_ALL = f"{_READY} ORDER BY {_column('id')}"


def ready(only: bool = False) -> str:
    """The ids of open Tasks in the bound `state` whose dependencies have all ended, in id order; with `only`, just
    the bound `only` Task's id when it is one."""
    return _READY_ONE if only else _READY_ALL


def ready_among(ids: Collection[str]) -> tuple[str, dict[str, Any]]:
    """The ids among `ids` of open Tasks whose dependencies have all ended, in any State: the SQL and its parameters."""
    params: dict[str, Any] = {}
    return f"SELECT {_column('id')} FROM {_T} WHERE {_in_ids(ids, params)} AND {_OPEN} AND {_UNBLOCKED}", params


#: The stream position of the newest change, one seek on the `seq` index; null when no Task has one.
POSITION = f"SELECT max({_column('seq')}) FROM {_T}"
#: The task, role and reference of each link of the bound roles that the tasks of the bound UUIDs hold, oldest first,
#: each list bound as one JSON array, so no read expands a parameter list: one seek of the links' index per task.
LINKED = (
    f'SELECT "task_id", "role", "ref" FROM {task_links.name} WHERE "task_id" IN (SELECT value FROM json_each(?)) '
    'AND "role" IN (SELECT value FROM json_each(?)) ORDER BY "at", "ref"'
)
#: Every link of the Task with the bound UUID, of any role, oldest first.
LINKS = f'SELECT "role", "ref", "requested_by", {epoch_sql('"at"')} AS "at" FROM "{task_links.name}" WHERE "task_id" = ? ORDER BY "at", "ref"'


def finished(ids: Collection[str]) -> tuple[str, dict[str, Any]]:
    """The ids among `ids` of Tasks that have ended, each one a primary-key seek: the SQL and its parameters."""
    params: dict[str, Any] = {}
    return f"SELECT {_column('id')} FROM {_T} WHERE {_in_ids(ids, params)} AND {_ENDED}", params


def stored_prs(ids: Collection[str]) -> tuple[str, dict[str, Any]]:
    """The id and `prs` of each of the Tasks `ids`: the SQL and its parameters."""
    params: dict[str, Any] = {}
    return f"SELECT {_named('id')}, {_named('prs')} FROM {_T} WHERE {_in_ids(ids, params)}", params


def float_json(column: str) -> str:
    """The column as a JSON value: SQLite renders a REAL to 15 digits, so a float is printed to the 17 that round-trip it."""
    return f"json(CASE WHEN ({column} IS NULL) THEN 'null' ELSE printf('%!.17g', {column}) END)"


#: A session id as `machine.fold.title_of` reads one, as a GLOB.
_SESSION = _q("-".join("[0-9a-f]" * length for length in (8, 4, 4, 4, 12)))
#: Each `MachineTask` field of a machine row but `trail`, over the columns `read_model` reads one by.
_MACHINE_ROW = {
    "rowId": '"row_id"',
    "machine": '"machine"',
    "id": '"task"',
    "task": '"task"',
    "title": f'CASE WHEN "task" GLOB {_SESSION} THEN "machine" ELSE "task" END',
    "model": "''",
    "state": '"state"',
    "steps": '"steps"',
    "active": iso_sql('"active_on"'),
}


def _trail(shape: Shape) -> str:
    # `->` keeps the stored text, so a float keeps its digits. `at` is read once a step, in a subquery whose `LIMIT`
    # keeps SQLite from flattening it: its ISO text names the value a dozen times, each a parse of the step.
    step = _keyed(shape, lambda name: iso_epoch_sql("step.at") if name == "at" else f"step.value -> {_q(name)}")
    steps = """SELECT key, value, value ->> '$.at' AS at FROM json_each("trail") LIMIT -1"""
    return f"json((SELECT json_group_array({step} ORDER BY step.key) FROM ({steps}) AS step))"


def machine_rows(shape: Shape) -> str:
    """The aggregate that joins machine rows by commas in task order, each the JSON object of `shape`."""
    pairs = (f"{_q(key)}, {_trail(sub) if sub else _MACHINE_ROW[name]}" for key, name, sub in shape)
    written = f"json_object({', '.join(pairs)})"
    return f"group_concat({written}, ',' ORDER BY \"task\")"


#: The UUID `task_uuid.of` gives the name bound as `:task`. `+:task` here and below: see `rows._NAMED`.
_UUID_OF_TASK = f"coalesce((SELECT {_column('uuid')} FROM {_T} WHERE {_column('id')} = +:task), :task)"


@cache
def task_arrays(shape: Shape) -> str:
    """The `machine_rows` of `shape` of the Task or run bound as `:task` on every machine, as `[machine, rows]` arrays
    nested in one row, so no machine costs its own wait for the GIL."""
    key = f"(SELECT {_column('id')} FROM {_T} WHERE {_column('uuid')} = mt.task_id)"
    placed = (
        f"SELECT mt.id AS row_id, {_skill_of('mt.machine_id')} AS machine, coalesce({key}, mt.task_id, mt.run) AS task, "
        f"{_key_of('mt.state_id')} AS state, mt.steps AS steps, mt.active_on AS active_on, mt.trail AS trail "
        f'FROM "{machine_tasks.name}" AS mt WHERE (mt.task_id = {_UUID_OF_TASK} OR mt.run = +:task) '
        f'AND mt.machine_id IS NOT (SELECT "id" FROM "{machines.name}" WHERE "name" = {_q(BOARD_MACHINE)})'
    )
    one = f"SELECT machine, {machine_rows(shape)} AS joined FROM ({placed}) GROUP BY machine"
    return f"SELECT json_group_array(json_array(machine, joined)) FROM ({one})"


#: The name `task_uuid.of` stores each asked-for task's rows under.
_UUID_ASKED = task_uuid.stored_sql("asked.value")


#: A Task's lane is drawn from its own row, so no read of machine rows lists its board row beside it.
_OFF_BOARD = f'm."name" <> {_q(BOARD_MACHINE)}'


def _asked_rows(*columns: str) -> str:
    """One row holding a `[machine, task, state, steps, active, *columns]` array for each of the `:machines` and `:tasks`
    that has a machine row. The machine stands in each arm of the join, or SQLite walks every row of the machine."""
    read = ", ".join(('m."name"', "asked.value", 's."key"', 'mt."steps"', epoch_sql("mt.active_on"), *columns))
    return (
        f"SELECT json_group_array(json_array({read})) "
        "FROM json_each(:tasks) AS asked CROSS JOIN json_each(:machines) AS wanted "
        f'CROSS JOIN "{machines.name}" AS m ON m."name" = wanted.value AND {_OFF_BOARD} '
        f'CROSS JOIN "{machine_tasks.name}" AS mt ON (mt."machine_id" = m."id" AND mt."task_id" = {_UUID_ASKED}) '
        f'OR (mt."machine_id" = m."id" AND mt."run" = {_UUID_ASKED}) LEFT JOIN {_STATES} AS s ON s."id" = mt."state_id"'
    )


#: The rows of a list of named tasks, whole (`ReadModel.machine_agents`).
AGENT_ROWS = _asked_rows('json(mt."trail")', 'json(mt."step_data")')


_RUN_TRAILS = ", ".join(
    f'(SELECT m."id" FROM "{machines.name}" AS m WHERE m."name" = {_q(name)})' for name in sorted(RUN_TRAIL_MACHINES)
)
#: Every event of the Task or run bound as `:task`, in one row (`ReadModel.task_events`).
TASK_EVENTS = (
    f"SELECT json_group_array(json_array(e.occurred_on, e.seq, {_skill_of('e.machine_id')}, e.event, "
    f'{_key_of("e.state_id")}, e.event_id, e.actor)) FROM "{machine_events.name}" AS e '
    f"WHERE (e.task_id = {_UUID_OF_TASK} OR e.run = +:task AND e.task_id IS NULL AND e.machine_id IN ({_RUN_TRAILS}))"
)
#: `TASK_EVENTS` of the machine bound as `:machine` alone.
MACHINE_TASK_EVENTS = (
    f'{TASK_EVENTS} AND e.machine_id = (SELECT m."id" FROM "{machines.name}" AS m WHERE m."name" = :machine)'
)
#: `_LIVE` for a Board that has a done State: one without (`:done` empty) has no live window.
_WINDOWED = f"(:done <> '' AND {_LIVE})"
#: Every live Task's rows and those of the rest, runs that are no Task among them, placed at or after `:since`, on every
#: machine, by ids alone. The second arm reads `ix_machine_tasks_machine_state` and never the row, whose trail is stored
#: before its `task_id`.
_COUNTED = (
    f'SELECT mt."machine_id", mt."state_id", mt."task_id" FROM {_T} CROSS JOIN "{machine_tasks.name}" AS mt '
    f'ON mt."task_id" = {_column("uuid")} WHERE {_WINDOWED} '
    'UNION ALL SELECT mt."machine_id", mt."state_id", mt."task_id" '
    f'FROM {_STATES} AS s CROSS JOIN "{machine_tasks.name}" AS mt ON mt."machine_id" = s."machine_id" '
    'AND mt."state_id" = s."id" AND mt."active_on" >= :since '
    f'WHERE mt."task_id" IS NULL OR mt."task_id" NOT IN (SELECT {_column("uuid")} FROM {_T} WHERE {_WINDOWED})'
)
#: How many rows of `_COUNTED` sit in each state of each machine bound as `:drawn`, as
#: `(machine, state, count, runs)`, `runs` those of no Task. It counts by ids and names only the groups; the `+` keeps
#: SQLite from seeking each task's rows once a drawn machine.
WINDOW_COUNTS = (
    'SELECT m."name", s."key", c.n, c.runs FROM (SELECT "machine_id", "state_id", count(*) AS n, '
    f'count(*) - count("task_id") AS runs FROM ({_COUNTED}) WHERE +"machine_id" IN (SELECT "id" FROM "{machines.name}" '
    f'WHERE "name" IN (SELECT value FROM json_each(:drawn)) AND "name" <> {_q(BOARD_MACHINE)}) GROUP BY "machine_id", "state_id") AS c '
    f'JOIN "{machines.name}" AS m ON m."id" = c."machine_id" LEFT JOIN {_STATES} AS s ON s."id" = c."state_id"'
)


def _keyed(shape: Shape, value: Callable[[str], str]) -> str:
    return "json_object(" + ", ".join(f"{_q(key)}, {value(name)}" for key, name, _ in shape) + ")"


def _at(cell: str, path: str, text: bool = False) -> str:
    """`cell`'s JSON value at `path`: JSON (`->`), or with `text` its SQL value (`->>`)."""
    return f"{cell} {'->>' if text else '->'} {_q(path)}"


def _source_json(held: str) -> str:
    """The stored `producer:key` text `held` as the API's source object, JSON null for none."""
    parts = f"'producer', substr({held}, 1, instr({held}, ':') - 1), 'key', substr({held}, instr({held}, ':') + 1)"
    return f"json(CASE WHEN coalesce({held}, '') = '' THEN 'null' ELSE json_object({parts}) END)"


def _text(name: str) -> str:
    return f"coalesce({_column(name)}, '')"


def _card_criteria(shape: Shape) -> str:
    # rows already in key order: the aggregate's own ORDER BY sorts each card's again
    checked = "CASE WHEN anon_1.checked THEN json('true') ELSE json('false') END"
    cells = {"kind": "anon_1.kind", "n": "anon_1.n", "text": "anon_1.text", "checked": checked, "proof": "anon_1.proof"}
    cells |= {name: f"nullif(anon_1.{name}, '')" for name in ("machine", "event")}
    cells["evidence"] = "CASE WHEN json_valid(anon_1.evidence) THEN json(anon_1.evidence) END"
    item = _keyed(shape, cells.__getitem__)
    rows = (
        f'SELECT "kind", "n", "text", "checked", "evidence", "proof", "machine", "event" FROM "{criteria.name}" '
        f'WHERE "task_id" = {_column("uuid")} AND "kind" = \'ac\' ORDER BY "n"'
    )
    # `json` around the subquery: a newer SQLite does not carry the JSON mark out of one, and the list arrives as a string
    return f"json((SELECT json_group_array({item}) FROM ({rows}) AS anon_1))"


def _card_frozen(shape: Shape) -> str:
    frozen = _column("frozen")
    held = f"(json_type({frozen}) = 'object' AND {frozen} != '{{}}')"
    return f"CASE WHEN {held} THEN {_keyed(shape, lambda name: _at(frozen, f'$.{name}'))} END"


def _card_ref(key: str, shape: Shape) -> str:
    """The item `key` names as a `Ref`."""
    return _keyed(shape, {"id": key, "key": key}.__getitem__)


def _milestone_key() -> str:
    return f'(SELECT "key" FROM "milestones" WHERE "id" = {_T}."milestone_id")'


def _card_dependencies(shape: Shape) -> str:
    """The dependencies as the `dependencies` resolver draws them, one per `task_waits` row naming a Task."""
    fixed = {
        "id": 'dependency."link"',
        "kind": "upper(dependency.kind)",
        "criterion": (
            f'(SELECT min(c."n") FROM "{wait_criteria.name}" AS w '
            f'JOIN "{criteria.name}" AS c ON c."id" = w."task_criterion_id" '
            f'WHERE w."task_wait_id" = dependency."link")'
        ),
        "question": "NULL",
        "source": _source_json("dependency.source"),
        "taskId": "dependency.uuid",
        "taskKey": "dependency.value",
        "taskTitle": "dependency.title",
        "taskState": "dependency.lane",
        "done": """json(CASE WHEN dependency."done" THEN 'true' ELSE 'false' END)""",
    }

    def part(name: str, sub: Shape | None) -> str:
        return _card_ref("dependency.value", sub or ()) if name == "task" else fixed[name]

    item = "json_object(" + ", ".join(f"{_q(key)}, {part(name, sub)}" for key, name, sub in shape) + ")"
    rows = (
        f'SELECT target."key" AS "value", {_column("uuid", "target")} AS "uuid", d."n" AS "n", d."dependency_kind" AS "kind", '
        f'd."source" AS "source", d."met" AS "done", d."id" AS "link", {_column("title", "target")} AS "title", '
        f"""coalesce({_key_of(_column("state_id", "target"))}, '') AS "lane" """
        f'FROM "{task_waits.name}" AS d JOIN {_T} AS target ON target."id" = d."depends_on_task_id" '
        f'WHERE d."task_id" = {_column("uuid")}'
    )
    built = (
        f'json((SELECT json_group_array({item} ORDER BY dependency."n", dependency."value") '
        f"FROM ({rows}) AS dependency))"
    )
    return f"CASE WHEN {_DEPENDS} THEN {built} ELSE json_array() END"


#: Whether the Task depends on any: most of a page do not, and each list built for none costs as much as a real one.
_DEPENDS = f'EXISTS (SELECT 1 FROM "{task_waits.name}" WHERE "task_id" = {_column("uuid")} AND "depends_on_task_id" IS NOT NULL)'
#: Those of its dependencies that no longer block it: each archived or ended.
_FINISHED = (
    f'SELECT json_group_array(target."key" ORDER BY d."n") FROM "{task_waits.name}" AS d '
    f'JOIN {_T} AS target ON target."id" = d."depends_on_task_id" WHERE d."task_id" = {_column("uuid")} '
    f"AND {_TARGET_ENDED}"
)
#: The columns of the fields a caller can edit; the lane, the holder, the freeze and what the board stamps are none. The
#: task actor's memory is left out too: its own saves must not make a caller's read stale.
_EDITABLE = [
    "title",
    "type",
    "priority",
    "impact",
    "urgency",
    "tier",
    "kind",
    "size",
    "model",
    "effort",
    "milestone_id",
    "source",
    "risks",
    "lens_notes",
    "start_criteria",
    "ask",
    "stuck",
    "description",
    "plan",
    "notes",
    "final_summary",
    "labels",
    "references",
    "documentation",
    "modified_files",
]


def etag_of(editable: bytes) -> str:
    """The `etag` of the editable fields `editable` holds, a row of `EDITABLE`. It hashes the values, not their text:
    the Rust and Python writers space and escape the same JSON differently."""
    return etag_over(from_json(editable))


def etag_over(values: Any) -> str:
    """`etag_of` for editable values already in memory, which need no JSON round trip."""
    return hashlib.sha256(to_json(values)).hexdigest()[:16]


def _owned(table: str, columns: str, order: str, where: str = "") -> str:
    """Each of the Task's rows of `table`, those `where` keeps, its `columns` as one array, in `order`."""
    # `|| ''` makes it text: SQLite releases differ on whether a subquery's JSON stays JSON, which changes the etag.
    rows = f'SELECT {columns} FROM "{table}" WHERE "task_id" = {_column("uuid")}{where} ORDER BY {order}'
    return f"(SELECT json_group_array(json_array({columns})) || '' FROM ({rows}))"


def _editable(name: str) -> str:
    """The SQL of the editable column `name`: a JSON one as JSON, so `etag_of` reads its values and not its text."""
    held = start_criteria(_column("uuid"), _column(name)) if name == "start_criteria" else _column(name)
    return f"json({held})" if isinstance(tasks.c[name].type, JSON) else held


#: A Task's editable columns, criteria, dependencies, relations and criterion waits as one JSON array, which `etag_of` hashes. A page hashes the
#: rows after its one step: a function SQLite calls per row takes Python's lock for each, 130 ms a page on a busy server.
EDITABLE = "json_array({})".format(
    ", ".join(
        (
            *map(_editable, _EDITABLE),
            _owned(
                criteria.name, '"kind", "n", "text", "checked", "evidence", "proof", "machine", "event"', '"kind", "n"'
            ),
            _owned(
                task_waits.name,
                '"depends_on_task_id"',
                '"depends_on_task_id"',
                ' AND "depends_on_task_id" IS NOT NULL',
            ),
            f"({dependency_needs(_column('uuid'))} || '')",
            _owned(task_relations.name, '"type", "related_task_id"', '"type"'),
        )
    )
)
EDITABLE_OF_KEY = f"SELECT CAST({EDITABLE} AS BLOB) FROM {_T} WHERE {_column('id')} = ?"

#: The SQL of each scalar card field as JSON, read as `summary_task`, `read_model_detail` and the `Task` resolvers draw it.
#: An archived Task is never workable and draws no phase, a lane the machine lacks keeps its label, and a milestone is
#: its key alone.
_PLAIN: dict[str, str] = {
    "id": _column("id"),
    "uuid": _column("uuid"),
    "key": _column("id"),
    "title": _column("title"),
    "state": f"coalesce({_key_of(_column('state_id'))}, '')",
    "impact": _text("impact"),
    "urgency": _text("urgency"),
    "source": _source_json(_column("source")),
    "tier": f"CASE WHEN EXISTS (SELECT 1 FROM json_each({_column('labels')}) WHERE value = {_q(OVERRIDE)}) THEN {_q(OVERRIDE)} "
    f"WHEN {_column('type')} = 'bug' THEN {_q(TierName.BUG)} "
    f"WHEN {_column('kind')} = 'decide' THEN {_q(TierName.DECIDE)} ELSE {_q(DEFAULT_TIER)} END",
    "assignee": holder_sql(_T),
    "sessionId": session_id_sql(_T),
    "labels": f"json({_column('labels')})",
    "type": _column("type"),
    "kind": _column("kind"),
    "size": _column("size"),
    "planRevisions": _column("plan_revisions"),
    "stateTimes": f"json({_column('state_times')})",
    "workable": f"json(CASE WHEN {_OPEN} AND ({_UNBLOCKED}) THEN 'true' ELSE 'false' END)",
    "created": iso_sql(_column("created_on")),
    "entered": iso_sql(_column("entered_on")),
    "previousLane": _key_of(_column("previous_id")),
    "phase": f"CASE WHEN {_column('archived_on')} IS NULL THEN {_key_of(_column('phase_id'))} END",
    "substate": f"CASE WHEN {_column('archived_on')} IS NULL THEN {_key_of(_column('substate_id'))} END",
    "startCriteria": f"json({start_criteria(_column('uuid'), _column('start_criteria'))})",
    "openWaits": "json((SELECT json_group_array(json(value)) "
    f"FROM json_each({start_criteria(_column('uuid'), _column('start_criteria'))}) WHERE value ->> 'kind' = {_q(CriteriaKind.EVENT)} "
    f"AND coalesce(value ->> 'gate', {_q(Gate.START)}) <> {_q(Gate.STOP)} AND NOT coalesce(value ->> 'met', 0)))",
    "updatedAt": iso_sql(_column("updated_on")),
    "milestone": _milestone_key(),
    "finishedDependencies": f"CASE WHEN {_DEPENDS} THEN json(({_FINISHED})) ELSE json_array() END",
    "rel": f"json_object('pull_requests', json({_column('prs')}))",
    "relV1": f"json_object('pullRequests', json({_column('prs')}))",
    "milestoneId": _column("milestone_id"),
    "completeTime": iso_sql(_column("completed_on")),
    "archiveTime": iso_sql(_column("archived_on")),
    # the closed stays in the lane the Task is in now, which the stay it is in is not among
    "stateTime": f"json(coalesce({_column('state_times')} -> ('$.\"' || {_key_of(_column('state_id'))} || '\"'), "
    """'{"seconds":0.0,"stays":0}'))""",
}
#: The SQL of each object card field as JSON, from the selection of it.
_OBJECTS: dict[str, Callable[[Shape], str]] = {
    "frozen": _card_frozen,
    "dependencies": _card_dependencies,
}
#: Every card field `page` writes; an object one takes a selection of fields its stored JSON holds.
CARD_JSON = frozenset({*_PLAIN, *_OBJECTS, "etag"})  # `page` answers `etag` apart from the card


#: A row of `page`: the card and its row parts.
CardRow = namedtuple(
    "CardRow", "card id lane ask assignee kind size model effort awaited resume_held slot_wanted refused skill substate"
)
#: The members of the task actor's memory the row parts after `awaited` answer.
_REMEMBERED = ("resume_held", "slot_wanted", "refused")


def card_row(shape: Shape) -> tuple[str, list[str]]:
    """A card's JSON object of `shape` and the columns of its Task: its `id` and the row parts the feed draws the rest
    of its fields from, as `CardRow` names them."""
    values = {name: _OBJECTS[name](sub or ()) if name in _OBJECTS else _PLAIN[name] for _, name, sub in shape}
    card = "json_object(" + ", ".join(f"{_q(key)}, {values[name]}" for key, name, _ in shape) + ")"
    live = f"{_column('archived_on')} IS NULL"  # an archived card draws no lane's session or ask
    attention = f"{live} AND {_column('state_id')} = {_state_id(Role.ATTENTION)}"
    columns = [
        _column("id"),
        f"CASE WHEN {live} THEN coalesce({_key_of(_column('state_id'))}, '') END",  # null: archived
        # `|| ''` keeps a JSON value the text it is, here and below: json_array would else embed it
        f"CASE WHEN ({attention}) THEN nullif(coalesce(({_column('stuck')} -> '$.ask') || '', {_column('ask')}), '{{}}') END",
        holder_sql(_T),
        _column("kind"),
        _column("size"),
        _column("model"),
        _column("effort"),
        # `awaited`: a paused task's card names its account's reset over any event it also awaits
        f"coalesce({_at(_column('actor_memory'), '$.paused')}, {_at(_column('actor_memory'), '$.awaited')}) || ''",
        *(f"({_at(_column('actor_memory'), f'$.{name}')}) || ''" for name in _REMEMBERED),
        f"CASE WHEN {live} THEN {_skill_of(_column('skill_id'))} END",
        _key_of(_column("substate_id")),
    ]
    return card, columns


def card_of_key(shape: Shape) -> str:
    """The SQL of the card in `shape` and the row parts of the one Task whose key `:task` binds, its `etag` apart."""
    card, columns = card_row(tuple(f for f in shape if f[1] in CARD_JSON and f[1] != "etag"))
    return f"SELECT {card}, json_array({', '.join(columns)}) FROM {_T} WHERE {_column('id')} = :task"


@dataclass(frozen=True)
class Selection:
    """Which Tasks a Task list keeps: every field named must hold, and None names none. `states` are state keys, `pull`
    the change ref a `delivers` or `cites` link names and `holders` the session ids whose held Tasks are kept. `completed` and `shelved` are the earliest a Task may
    have been completed or archived, which reach every such Task, drawn or not."""

    ids: Collection[str] | None = None
    states: Collection[str] | None = None
    label: str | None = None
    milestone: str | None = None
    holders: Collection[str] | None = None
    source: str | None = None
    q: str | None = None
    pull: str | None = None
    archived: bool | None = None
    completed: float | None = None
    shelved: float | None = None
    #: Comparisons that must all hold, each group by any one of its terms (`_term`).
    terms: Sequence[Sequence[Term]] = ()
    #: With no `archived`, archived Tasks are kept too, as `ids` keeps them.
    reaches_archived: bool = False
    #: The archived alone are listed by when they were archived, which no later change moves.
    by_archival: bool = False

    @property
    def newest_first(self) -> bool:
        """The archived Tasks alone are listed newest first; every other list is in id order."""
        return self.archived is True


def _lowered(value: str, q: str) -> str:
    # SQLite's `lower` folds ASCII alone: any other needle is matched by the `py_lower` `ReadModel` registers
    return f"lower({value})" if q.isascii() else f"py_lower({value})"


def _timed(selection: Selection) -> bool:
    return selection.completed is not None or selection.shelved is not None


def _union(sides: list[str]) -> str:
    if not sides:
        return "0"
    if len(sides) == 1:  # as a condition of its own it can walk its index in the list's order
        return f"({sides[0]})"
    keys = " UNION ALL ".join(f"SELECT {_column('id')} FROM {_T} WHERE {side}" for side in sides)
    return f"{_column('id')} IN ({keys})"


def _timed_sides(selection: Selection) -> list[str]:
    """The conditions on the live and archived Tasks `completed` or `shelved` can keep, each one range of an index: a
    Task last changed no earlier than it was completed."""
    if selection.shelved is not None:
        kept = f"{_column('archived_on')} IS NOT NULL AND {_column('archived_on')} >= :shelved"
        return [] if selection.archived is False else [kept]
    changed = f"{_column('updated_on')} >= :completed"
    live = f"{_UNARCHIVED} AND {_column('state_id')} = {_DONE} AND {changed}"
    gone = f"{_column('archived_on')} IS NOT NULL AND {changed}"
    return {True: [gone], False: [live], None: [live, gone]}[selection.archived]


def _scope(selection: Selection) -> str:
    if _timed(selection):
        return _union(_timed_sides(selection))
    if selection.archived:
        return f"{_column('archived_on')} IS NOT NULL"
    if selection.archived is None and (selection.ids is not None or selection.reaches_archived):
        return "1"
    unfinished = any(all(term.field == "ended" and not term.value for term in group) for group in selection.terms)
    return _UNARCHIVED if unfinished and selection.ids is None else f"{_column('archived_on')} IS NULL"


def _selected(selection: Selection) -> tuple[list[str], dict[str, Any]]:
    """The conditions `selection` puts on a Task and the parameters they bind besides `done_params`."""
    where, params = [_scope(selection)], {}
    if selection.ids is not None:
        where.append(f"{_column('id')} IN (SELECT value FROM json_each(:ids))")
        params["ids"] = to_json(list(selection.ids)).decode()
    if selection.states is not None:
        where.append(_HELD_IN["state"].format("(SELECT value FROM json_each(:states))"))
        params["states"] = to_json(list(selection.states)).decode()
    if selection.completed is not None:
        where.append(f"{_column('completed_on')} >= :completed")
        params["completed"] = stored(selection.completed)
    if selection.shelved is not None:
        params["shelved"] = stored(selection.shelved)
    if selection.label is not None:
        held = _HELD_IN["labels"].format("(:label)")
        where.append(_prefiltered(held, [selection.label], "label", params))
        params["label"] = selection.label
    if selection.milestone is not None:
        where.append(f'{_column("milestone_id")} = (SELECT "id" FROM "milestones" WHERE "key" = :milestone)')
        params["milestone"] = selection.milestone
    if selection.holders is not None:
        where.append(_HELD_IN["assignee"].format("(SELECT value FROM json_each(:holders))"))
        params["holders"] = to_json(list(selection.holders)).decode()
    if selection.source is not None:
        where.append(_HELD_IN["source"].format("(:source)"))
        params["source"] = selection.source
    if (q := selection.q) is not None:
        where.append(_holds_text(q, "q"))
        params["q"] = q.lower()
    if selection.pull is not None:
        where.append(_links_to("pull"))
        params["pull"] = selection.pull.lower()
    for n, group in enumerate(selection.terms):
        if {term.value for term in group if term.field == "archived"} == {True, False}:
            continue  # every Task meets it, and asking reads each row
        any_of = " OR ".join(_term(term, f"term{n}_{m}", params) for m, term in enumerate(group))
        where.append(f"({any_of})")
    if sources := _sources_required(selection.terms):
        # bound one by one: SQLite reads the index for a list of values it can count, not for a subquery's
        params.update({f"sourced_{n}": source for n, source in enumerate(sources)})
        where.append(f"{_column('source')} IN ({', '.join(f':sourced_{n}' for n in range(len(sources)))})")
    return where, params


def _sources_required(terms: Sequence[Sequence[Term]]) -> list[str]:
    """The stored sources a Task may hold when `terms` require both its producer and its key, empty otherwise. The
    column's own text is what its index finds; the condition on each half alone reads every Task."""
    required = {group[0].field: group[0].value for group in terms if len(group) == 1 and group[0].op == "="}
    producers, keys = required.get("source.producer", ()), required.get("source.key", ())
    if "" in producers:  # a Task with no source has the empty producer, and no `:` to pair on
        return []
    return [f"{producer}:{key}" for producer in producers for key in keys]


def _stored_as_is(text: str) -> bool:
    """Whether a stored JSON list holds `text` unescaped, so it can be matched against the column's own text."""
    return text.isascii() and text.isprintable() and not {'"', "\\"} & set(text)


def _prefiltered(held: str, labels: Collection[str], name: str, params: dict[str, Any]) -> str:
    """`held`, asked only of a Task whose labels' text names one of `labels`: that is far cheaper than parsing it."""
    if not labels or not all(map(_stored_as_is, labels)):
        return held
    params.update({f"{name}_{n}": f'"{label}"' for n, label in enumerate(labels)})
    named = " OR ".join(f"instr({_column('labels')}, :{name}_{n}) > 0" for n in range(len(labels)))
    return f"(({named}) AND {held})"


def _holds_text(q: str, name: str) -> str:
    """Whether the Task's key, title or a label holds `q`, lower-cased and bound as `name`."""
    held = f"instr({_lowered('{}', q)}, :{name}) > 0"
    labelled = f"EXISTS (SELECT 1 FROM json_each({_column('labels')}) WHERE {held.format('value')})"
    if _stored_as_is(q):  # the list's text holds such a needle as it is: parse only a hit
        labelled = f"{held.format(_column('labels'))} AND {labelled}"
    return f"({held.format(_column('id'))} OR {held.format(_column('title'))} OR {labelled})"


def _links_to(name: str) -> str:
    """Whether the Task links to the pull request bound as `name`: typed, so it matches in either case; only
    open Tasks cite."""
    return (
        f'({_OPEN} AND {_column("uuid")} IN (SELECT "task_id" FROM "{task_links.name}" '
        f'WHERE lower("ref") = lower(:{name}) AND "role" IN ({_LINK_ROLES})))'
    )


#: Whether the session link `s` is a harness session's, and whether no link of its Task is newer. The second reads the
#: Task's other links, so a filter asks it last.
_HARNESS_LINK = f's."harness" IN ({", ".join(_q(harness) for harness in ADAPTERS)})'
_NEWEST_LINK = (
    f'NOT EXISTS (SELECT 1 FROM "{session_tasks.name}" AS n WHERE n."task_id" = s."task_id" '
    f"AND {SESSION_LINKED.format('n')} > {SESSION_LINKED.format('s')})"
)
#: Whether the machine row `r` is part of where its Task is now: a current board row, or a current row a parent's state
#: opened. The store keeps such a row current only while its parent is in that state, and a row no link opened is none.
_PLACE = (
    f'r."left_on" IS NULL AND (r."parent_state_id" IS NOT NULL OR r."machine_id" = '
    f'(SELECT "id" FROM "{machines.name}" WHERE "name" = {_q(TASK_MACHINE)}))'
)
#: Whether the Task holds one of the values of the list `{0}`, by the filter field that names it.
_HELD_IN = {
    # `CROSS JOIN` reads the named states first; the index is named, since a long-run store's statistics pick the one
    # that also holds every row a task has left. A working Task has a phase before its first step gives it a row
    "machineStateId": (
        f'{_column("uuid")} IN (SELECT r."task_id" FROM {_STATES} AS s CROSS JOIN "{machine_tasks.name}" AS r '
        'INDEXED BY ix_machine_tasks_current ON r."machine_id" = s."machine_id" AND r."state_id" = s."id" '
        f'WHERE s."id" IN {{0}} AND {_PLACE} UNION ALL SELECT p."task_id" FROM {phases.name} AS p '
        f'JOIN {_T} AS w ON w."id" = p."task_id" WHERE w."archived_on" IS NULL AND p."phase_id" IN {{0}})'
    ),
    "id": f"({_column('id')} IN {{0}} OR {_column('uuid')} IN {{0}})",
    "state": _in_lanes(
        f'(SELECT s."id" FROM {_STATES} AS s JOIN "{machines.name}" AS m ON m."id" = s."machine_id" '
        'WHERE m."name" = :machine AND s."key" IN {0})'
    ),
    # A session holds the Tasks it is the stored holder of, and each Task another id holds whose newest session link is its
    # own: the id a resume or model switch gave it, linked before the holder is re-pinned. An unheld Task holds `''`.
    "assignee": (
        f"({holder_sql(_T)} IN {{0}} OR ({holder_sql(_T)} <> '' AND {_column('uuid')} IN "
        f'(SELECT s."task_id" FROM "{session_tasks.name}" AS s WHERE {_HARNESS_LINK} '
        'AND (s."session" IN {0} OR EXISTS (SELECT 1 FROM json_each(s."harness_ids") WHERE value IN {0})) '
        f"AND {_NEWEST_LINK})))"
    ),
    # sought by the row's id, not through `session_id_sql`, which would read every Task
    "sessionId": (
        f'{_column("uuid")} IN (SELECT s."task_id" FROM "{session_tasks.name}" AS s '
        f'WHERE s."id" IN {{0}} AND s."state" <> \'{SessionState.ENDED}\')'
    ),
    "source": f"{_text('source')} IN {{0}}",
    # the two halves of the stored `producer:key`, each empty for a Task with no source
    "source.producer": f"substr({_text('source')}, 1, instr({_text('source')}, ':') - 1) IN {{0}}",
    "source.key": (
        f"CASE WHEN instr({_text('source')}, ':') = 0 THEN '' "
        f"ELSE substr({_text('source')}, instr({_text('source')}, ':') + 1) END IN {{0}}"
    ),
    "labels": f"EXISTS (SELECT 1 FROM json_each({_column('labels')}) WHERE value IN {{0}})",
    "milestoneId": (
        f"({_column('milestone_id')} IN {{0}} OR {_column('milestone_id')} IN "
        '(SELECT "id" FROM "milestones" WHERE "key" IN {0}))'
    ),
}
_TIME_COLUMNS = {"completedOn": "completed_on", "archivedOn": "archived_on"}


def _term(term: Term, name: str, params: dict[str, Any]) -> str:
    """The condition of one filter term, its value bound into `params` as `name`."""
    field, op, value = term
    if field == "archived":
        return f"{_column('archived_on')} IS {'NOT NULL' if value else 'NULL'}"
    if field == "ended":
        return _ENDED_AMONG_ALL if value else _OPEN_AMONG_ALL
    if column := _TIME_COLUMNS.get(field):
        params[name] = stored(value)
        return f"{_column(column)} {op} :{name}"
    if field in ("q", "pull"):
        params[name] = value
        return _holds_text(value, name) if field == "q" else _links_to(name)
    params[name] = to_json(list(value)).decode()
    held = _HELD_IN[field].format(f"(SELECT value FROM json_each(:{name}))")
    if field == "labels":
        held = _prefiltered(held, value, name, params)
    if field == "sessionId" and "" in value:  # no row's id names them: the Tasks with no live session
        held = f"({held} OR {session_id_sql(_T)} IS NULL)"
    return f"({held}) IS NOT TRUE" if op == "!=" else held  # a Task holding none of the field meets `!=`


#: What a filter reads of each Task keyed in `:ids` that its card does not show, as one object by key: the holder and
#: its newest links (each its session and the ids of its harness), its milestone's key, whether it ended, the pull
#: requests an open one links to, and the stored texts of its three times.
FILTER_FACTS = (
    f"SELECT json_group_object({_column('id')}, json_object("
    f"'holder', {holder_sql(_T)}, "
    '\'links\', json((SELECT json_group_array(json_array(s."session", json(s."harness_ids"))) '
    f'FROM "{session_tasks.name}" AS s WHERE s."task_id" = {_column("uuid")} AND {_HARNESS_LINK} AND {_NEWEST_LINK})), '
    f"'milestone', {_milestone_key()}, "
    f"'ended', json(CASE WHEN {_ENDED} THEN 'true' ELSE 'false' END), "
    f'\'states\', json((SELECT json_group_array(r."state_id") FROM "{machine_tasks.name}" AS r '
    f'WHERE r."task_id" = {_column("uuid")} AND {_PLACE})), '
    f"'phase', CASE WHEN {_UNARCHIVED} THEN {_column('phase_id')} END, "
    f'\'pulls\', json((SELECT json_group_array(lower("ref")) FROM "{task_links.name}" '
    f'WHERE "task_id" = {_column("uuid")} AND "role" IN ({_LINK_ROLES}) AND {_OPEN})), '
    f"'completed', {_column('completed_on')}, 'updated', {_column('updated_on')}, 'archived', {_column('archived_on')})) "
    f"FROM {_T} WHERE {_column('id')} IN (SELECT value FROM json_each(:ids))"
)


def page(shape: Shape, selection: Selection, after: tuple[float, str] | None) -> tuple[str, dict[str, Any]]:
    """The first `:limit` Tasks `selection` keeps past `after` (the last page's final `updated_on` and id) as one row, since
    the driver drops Python's lock around every row it steps: their cards' JSON texts joined by U+001E, which JSON text
    holds only escaped, as UTF-8 bytes no caller has to decode and encode again, and a JSON array of each one's row parts
    with its `updated_on` last, both in one unspecified order, and in that order each one's `EDITABLE` joined as the
    cards are, null when `shape` names no `etag`.
    Returns the SQL and the parameters it binds besides `attention`, `limit` and `done_params`."""
    where, params = _selected(selection)
    order = _column("id")
    at = _column("archived_on" if selection.by_archival else "updated_on")
    if selection.newest_first:
        order = f"{at} DESC, {order}"
    if after is not None:
        past = f"{_column('id')} > :after"
        if selection.newest_first:
            past = f"{at} <= :after_at AND ({at} < :after_at OR {past})"  # the first term is the index's seek
            params["after_at"] = stored(after[0])
        where.append(past)
        params["after"] = after[1]
    card, columns = card_row(tuple(field for field in shape if field[1] != "etag"))
    hashed = any(name == "etag" for _, name, _ in shape)
    editable = f"CAST(group_concat({EDITABLE}, char(30)) AS BLOB)" if hashed else "NULL"
    keys = f"SELECT {_column('id')} FROM {_T} WHERE {' AND '.join(where)} ORDER BY {order} LIMIT :limit"
    row = f"json_array({', '.join(columns)}, {float_json(epoch_sql(at))})"  # whole: the order and the cursor
    return (
        f"SELECT CAST(group_concat({card}, char(30)) AS BLOB), json_group_array({row}), {editable} "
        f"FROM {_T} WHERE {_column('id')} IN ({keys})",
        params,
    )


def count(selection: Selection) -> tuple[str, dict[str, Any]]:
    """How many Tasks `selection` keeps: the SQL and the parameters it binds besides `done_params`."""
    where, params = _selected(selection)
    scopes = where[:1]
    if selection.ids is None and _timed(selection):
        scopes = _timed_sides(selection) or scopes
    counts = " + ".join(f"(SELECT count(*) FROM {_T} WHERE {' AND '.join([scope, *where[1:]])})" for scope in scopes)
    return f"SELECT {counts}", params


#: A criterion whole, as `listed` reads it.
_CRITERION: Shape = (("kind", "kind", None), ("n", "n", None), ("text", "text", None), ("checked", "checked", None))


def _in_ids(ids: Collection[str], params: dict[str, Any]) -> str:
    """Whether the Task is one of `ids`, bound into `params`; none of an empty `ids`."""
    named = {f"id{n}": task for n, task in enumerate(ids)}
    params.update(named)
    return f"{_column('id')} IN ({', '.join(f':{name}' for name in named)})"


def _json_value(column: ColumnElement[Any]) -> str:
    """The column of a one-row statement's `anon_2` rows as a JSON value, by its type."""
    cell = f'anon_2."{column.key}"'
    if isinstance(column.type, JSON):
        return f"json({cell})"
    if isinstance(column.type, Boolean):
        return f"json(CASE WHEN {cell} THEN 'true' ELSE 'false' END)"
    return float_json(epoch_sql(cell)) if isinstance(column.type, UtcDateTime) else cell


def listed(
    columns: Collection[str], workable: bool, with_criteria: bool, only: Collection[str] | None
) -> tuple[str, dict[str, Any]]:
    """The live Tasks (changed since the bound `since`), those of `only` when given, as one JSON array in id order, each
    holding only `columns`, whether it is `ready` when `workable` and its `criteria` when asked: the SQL and the
    parameters it binds besides `since` and `done_params`."""
    chosen = [column for column in (*CARD, tasks.c.prs) if column.key in columns]
    selected = [_named(str(column.key)) for column in chosen]
    fields = [f"{_q(str(column.key))}, {_json_value(column)}" for column in chosen]
    if workable:
        selected.append(f"({_OPEN} AND {_UNBLOCKED}) AS ready")
        fields.append("'ready', json(CASE WHEN anon_2.ready THEN 'true' ELSE 'false' END)")
    if with_criteria:
        selected.append(f"{_card_criteria(_CRITERION)} AS criteria")
        fields.append("'criteria', json(anon_2.criteria)")
    params: dict[str, Any] = {}
    where = _LIVE if only is None else f"{_LIVE} AND {_in_ids(sorted(only), params)}"
    rows = f"SELECT {', '.join(selected)} FROM {_T} WHERE {where}"
    return (
        f'SELECT json_group_array(json_object({", ".join(fields)}) ORDER BY anon_2."id") FROM ({rows}) AS anon_2',
        params,
    )
