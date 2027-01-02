"""The statements that read the Task tables: each is one index seek or one bounded index range, never a table scan.

`ReadModel` runs them; the tests EXPLAIN them. Archived Tasks stay out of every live query by the `archived_on IS NULL`
predicate the partial indexes carry, so the cost of a read follows the live board, not the whole History. A read of open
Tasks also leaves out each one whose state its machine marks as an end (`is_open`).
"""

import json
from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BindParameter,
    Boolean,
    ColumnElement,
    CompoundSelect,
    Integer,
    Select,
    String,
    and_,
    bindparam,
    case,
    column,
    exists,
    func,
    literal_column,
    or_,
    select,
    text,
    type_coerce,
    union_all,
)

from starpulse.contracts.values.pull_values import TaskLinkRole
from starpulse.contracts.values.state_values import Role
from starpulse.contracts.values.store_values import SessionState
from starpulse.event_log.readmodel.tables import (
    PLAIN_KIND,
    criteria,
    lane_of,
    placed,
    proofs,
    task_waits,
    tasks,
    wait_criteria,
)
from starpulse.event_log.schema.tables import (
    machine_events,
    milestones,
    session_tasks,
    spend_records,
    spend_weights,
    task_links,
    task_spend,
)
from starpulse.event_log.store.board_tables import TASK_MACHINE, machine_states, machines
from starpulse.event_log.store.state_rows import END_STATE_IDS

#: The Task model's `id` and `uuid` as a row read by name holds them: the table stores them as `key` and `id`.
ID, UUID = tasks.c.id.label("id"), tasks.c.uuid.label("uuid")


def _live_session(table: str, column: str) -> str:
    """The SQL of `column` of the live session row of the Task of `table`, null with none: a Task has at most one."""
    return (
        f'(SELECT h."{column}" FROM "{session_tasks.name}" AS h '
        f'WHERE h."task_id" = {table}."{tasks.c.uuid.name}" AND h."state" <> \'{SessionState.ENDED}\')'
    )


def holder_sql(table: str) -> str:
    """The SQL of the session holding the Task of `table`, a row of the tasks table: its live session row's, empty with
    none."""
    return f"coalesce({_live_session(table, 'session')}, '')"


def session_id_sql(table: str) -> str:
    """The SQL of the UUID of the session row holding the Task of `table`, null with none."""
    return _live_session(table, "id")


def claimed_sql(table: str) -> str:
    """The SQL of the session the Task of `table` records as its holder, which the task actor's next write compares
    against: the one whose row its last claim marked, empty with none. A dispatch's row is live before its claim."""
    return (
        f'coalesce((SELECT c."session" FROM "{session_tasks.name}" AS c '
        f'WHERE c."task_id" = {table}."{tasks.c.uuid.name}" AND c."claimed_on" IS NOT NULL), \'\')'
    )


HOLDER = type_coerce(literal_column(holder_sql(f'"{tasks.name}"')), String).label("assignee")
CLAIMED = type_coerce(literal_column(claimed_sql(f'"{tasks.name}"')), String).label("assignee")


def dependency_keys(task: str) -> str:
    """The SQL of the JSON array of the keys of the Tasks the Task stored under the id `task` waits on, in the order it
    lists them: its `task_waits` rows of the kind `task`, read with its own."""
    return (
        f'(SELECT json_group_array(target."key" ORDER BY d."n") FROM "{task_waits.name}" AS d '
        f'JOIN "{tasks.name}" AS target ON target."id" = d."depends_on_task_id" WHERE d."task_id" = {task})'
    )


#: A Task's dependencies as a list of keys, read in the statement that reads the Task.
DEPENDENCIES = type_coerce(literal_column(dependency_keys(f'"{tasks.name}"."id"')), JSON).label("dependencies")


def dependency_needs(task: str) -> str:
    """The SQL of the JSON array of the `KEY#K` criteria the Task stored under the id `task` waits for, each `K` the
    number its criterion has now."""
    return (
        f'(SELECT json_group_array(target."key" || \'#\' || c."n" ORDER BY d."n", c."n") '
        f'FROM "{task_waits.name}" AS d JOIN "{tasks.name}" AS target ON target."id" = d."depends_on_task_id" '
        f'JOIN "{wait_criteria.name}" AS w ON w."task_wait_id" = d."id" '
        f'JOIN "{criteria.name}" AS c ON c."id" = w."task_acceptance_criterion_id" WHERE d."task_id" = {task})'
    )


#: A Task's criterion waits, read in the statement that reads the Task.
DEPENDENCY_NEEDS = type_coerce(literal_column(dependency_needs(f'"{tasks.name}"."id"')), JSON).label("dependency_needs")


def dependency_marks(task: str) -> str:
    """The SQL of the `{key: {kind, source}}` of the dependencies an incident parked the Task stored under the id `task`
    on, read from its `task_waits` rows."""
    return (
        f'(SELECT json_group_object(target."key", json_object(\'kind\', d."dependency_kind", \'source\', d."source")) '
        f'FROM "{task_waits.name}" AS d JOIN "{tasks.name}" AS target ON target."id" = d."depends_on_task_id" '
        f'WHERE d."task_id" = {task} AND d."dependency_kind" != \'{PLAIN_KIND}\')'
    )


def start_criteria(task: str, column: str) -> str:
    """The SQL of the Start Criteria of the Task stored under the id `task`: `column`, with each entry stored as a row, a
    wait of `task_waits` or a pushback's proof, back at its place."""
    waits = f'"{task_waits.name}" AS w WHERE w."task_id" = {task} AND w."depends_on_task_id" IS NULL'
    pushbacks = (
        f'"{criteria.name}" AS c JOIN "{proofs.name}" AS p ON p."task_acceptance_criterion_id" = c."id" '
        f'WHERE c."task_id" = {task} AND c."n" IS NULL AND p."type" = \'PUSHBACK\''
    )
    # the criterion holds the words and the proof whether it is met, which an entry that never said stays silent on
    said = 'json_set(p."entry", \'$.subject\', c."text")'
    pushback = (
        f"CASE WHEN p.\"met\" OR json_type(p.\"entry\", '$.met') IS NOT NULL THEN json_set({said}, '$.met', "
        f"json(CASE WHEN p.\"met\" THEN 'true' ELSE 'false' END)) ELSE {said} END"
    )
    apart = (
        f'SELECT w."entry" AS entry, w."n" AS n FROM {waits} UNION ALL SELECT {pushback}, p."place" FROM {pushbacks}'
    )
    return (
        f"CASE WHEN NOT EXISTS (SELECT 1 FROM {waits}) AND NOT EXISTS (SELECT 1 FROM {pushbacks}) THEN {column} ELSE "
        "(SELECT json_group_array(json(entry) ORDER BY slot, kept, n) FROM ("
        # `slot` counts the kept entries before an entry, so one stored apart sorts ahead of the kept one it preceded
        f"SELECT entry, n - row_number() OVER (ORDER BY n) + 1 AS slot, 0 AS kept, n FROM ({apart}) UNION ALL "
        f"SELECT value, row_number() OVER (ORDER BY key) - 1, 1, key FROM json_each({column}))) END"
    )


#: Each numbered criterion as a Task's record draws it: `checked` when all its proofs are met, the rest its first
#: proof's. The Rust writer reads the same (`board.rs`).
CRITERION_ITEMS = (
    '(SELECT c."id", c."task_id", \'ac\' AS "kind", c."n", c."text", NOT EXISTS (SELECT 1 '
    f'FROM "{proofs.name}" AS u WHERE u."task_acceptance_criterion_id" = c."id" AND NOT u."met") AS "checked", p."evidence", '
    'lower(replace(p."type", \'_\', \'-\')) AS "proof", p."machine", p."event" '
    f'FROM "{criteria.name}" AS c JOIN "{proofs.name}" AS p ON p."id" = (SELECT "id" FROM "{proofs.name}" '
    'WHERE "task_acceptance_criterion_id" = c."id" ORDER BY "n" LIMIT 1) WHERE c."n" IS NOT NULL)'
)

#: A Task's Start Criteria, waits and all, read in the statement that reads the Task.
START_CRITERIA = type_coerce(
    literal_column(start_criteria(f'"{tasks.name}"."id"', f'"{tasks.name}"."start_criteria"')), JSON
).label("start_criteria")


#: The key of the milestone a Task names, as the Task model holds it: empty when it names none.
MILESTONE = func.coalesce(
    select(milestones.c.key).where(milestones.c.id == tasks.c.milestone_id).scalar_subquery(), ""
).label("milestone")


def _key_of(state_id: ColumnElement[str], name: str) -> ColumnElement[str]:
    return select(machine_states.c.key).where(machine_states.c.id == state_id).scalar_subquery().label(name)


def state_named(key: str | BindParameter[str]) -> ColumnElement[str]:
    """The id of the Board machine's state `key` names (or a parameter that will), null when it names none."""
    return (
        select(machine_states.c.id)
        .join(machines, machines.c.id == machine_states.c.machine_id)
        .where(machines.c.name == TASK_MACHINE, machine_states.c.key == key)
        .scalar_subquery()
    )


#: The id of the lane state the enclosing statement's Task is in: its current board row's.
LANE: ColumnElement[str] = literal_column(lane_of(f'"{tasks.name}"."id"'))


def _in_done(done: str) -> ColumnElement[bool]:
    return state_named(done) == LANE


#: The key of the lane state of a Task and of its `previous_id`, null for none.
STATE_KEY, PREVIOUS_KEY = _key_of(LANE, "state_key"), _key_of(tasks.c.previous_id, "previous_key")
#: The lane a Task shows as the label of its lane state and `previous_id`, empty for none, as the Task model holds them,
#: and the phase, substate and skill flow of a working Task (`task_phases`), null for none.
STATE = func.coalesce(select(machine_states.c.label).where(machine_states.c.id == LANE).scalar_subquery(), "").label(
    "state"
)
PREVIOUS = func.coalesce(
    select(machine_states.c.label).where(machine_states.c.id == tasks.c.previous_id).scalar_subquery(), ""
).label("previous")
_PLACED = {
    name: literal_column(placed(name, f'"{tasks.name}"."id"')) for name in ("phase_id", "substate_id", "skill_id")
}
PHASE, SUBSTATE = _key_of(_PLACED["phase_id"], "phase"), _key_of(_PLACED["substate_id"], "substate")
SKILL = select(machines.c.name).where(machines.c.id == _PLACED["skill_id"]).scalar_subquery().label("skill")


def _holds(role: str) -> ColumnElement[bool]:
    return exists(select(machine_states.c.id).where(machine_states.c.id == LANE, machine_states.c.role == role))


_BOARD_DRAWS_FINAL = exists(
    select(machine_states.c.id)
    .join(machines, machines.c.id == machine_states.c.machine_id)
    .where(machines.c.name == TASK_MACHINE, machine_states.c.role == Role.FINAL)
)
#: Whether the Task is archived, as `fold` derives it: it holds a final state, or, on a Board that declares none, it has an
#: archive time and is not Done.
ARCHIVED = or_(
    _holds(Role.FINAL), and_(tasks.c.archived_on.is_not(None), ~_holds(Role.DONE), ~_BOARD_DRAWS_FINAL)
).label("archived")

SUMMARY = (
    ID,
    tasks.c.seq,
    tasks.c.version,
    tasks.c.title,
    tasks.c.type,
    STATE,
    STATE_KEY,
    PREVIOUS_KEY,
    tasks.c.priority,
    MILESTONE,
    HOLDER,
    PREVIOUS,
    ARCHIVED,
    tasks.c.archived_on,
    tasks.c.labels,
    tasks.c.kind,
    tasks.c.size,
    START_CRITERIA,
    tasks.c.ask,
    tasks.c.stuck,
    tasks.c.created_on,
    tasks.c.entered_on,
    tasks.c.updated_on,
    UUID,
    tasks.c.aliases,
    tasks.c.actor_memory,
    type_coerce(literal_column(dependency_marks(f'"{tasks.name}"."id"')), JSON).label("dependency_kinds"),
    DEPENDENCY_NEEDS,
    tasks.c.model,
    tasks.c.effort,
    tasks.c.impact,
    tasks.c.urgency,
    tasks.c.tier,
    tasks.c.source,
    tasks.c.frozen,
)


#: What a card on the page draws that a delta summary leaves out.
CARD = (
    *SUMMARY,
    tasks.c.description,
    tasks.c.final_summary,
    DEPENDENCIES,
    tasks.c.references,
    PHASE,
    SUBSTATE,
    SKILL,
)
#: The columns a `snapshot` summary holds, by name.
CARD_COLUMNS = frozenset(column.name for column in CARD)


def unarchived() -> ColumnElement[bool]:
    """Whether the Task is unarchived. SQLite's counts say most Tasks are, so left alone it scans the table; `unlikely`
    keeps it on the partial indexes, which reject a finished Task without reading its row."""
    return func.unlikely(tasks.c.archived_on.is_(None))


def live(done: str, since: float | BindParameter[Any]) -> ColumnElement[bool]:
    """The live Tasks: unarchived, and either outside the done lanes or changed at or after `since`.

    A Task changed since is kept from its own row; any other seeks its board row.
    """
    return and_(unarchived(), or_(tasks.c.updated_on >= since, LANE.is_not(state_named(done))))


#: Whether the Task's state is one its machine marks as an end, final or resting.
_AT_END = literal_column(f"coalesce({lane_of(f'"{tasks.name}"."id"')} IN ({END_STATE_IDS}), 0)", Boolean())


def is_open() -> ColumnElement[bool]:
    """Whether the Task is open: unarchived, and in no state that ends it."""
    return and_(unarchived(), ~_AT_END)


def delivered_by_open(ref: ColumnElement[str]) -> ColumnElement[bool]:
    """Whether an open Task (`is_open`) holds a `delivers` link to the change `ref` of the enclosing statement."""
    other = task_links.alias()
    return exists(
        select(other.c.task_id)
        .join(tasks, tasks.c.uuid == other.c.task_id)
        .where(other.c.ref == ref, other.c.role == TaskLinkRole.DELIVERS, is_open())
    )


def open_task(done: str) -> ColumnElement[bool]:
    """The open Tasks (`is_open`) outside the done lane, whatever their age."""
    return and_(is_open(), LANE.is_not(state_named(done)))


_FINISHED = state_named(bindparam("finished")) == LANE

#: A milestone's unarchived tasks and its tasks in the lane the parameter `finished` names (a Done task holds no archive
#: time), as the JSON array `[total, finished]`: one seek of the milestone's tasks answers both. A column of a `select`
#: over `milestones`, built once.
MILESTONE_COUNTS = (
    select(func.json_array(func.count(), func.coalesce(func.sum(case((_FINISHED, 1), else_=0)), 0)))
    .where(tasks.c.milestone_id == milestones.c.id, or_(tasks.c.archived_on.is_(None), _FINISHED))
    .scalar_subquery()
    .label("counts")
)


def open_milestone_counts() -> Select:
    """The key and `MILESTONE_COUNTS` of each milestone not archived."""
    return select(milestones.c.key, MILESTONE_COUNTS).where(milestones.c.archived.is_(False))


def held_tasks(finished: bool = False) -> Select[Any, Any, str]:
    """The key and State of each open Task (`is_open`); with `finished`, of each unarchived one, ended ones of any age
    included, which is every Task a machine change must still find a State for."""
    kept = unarchived() if finished else is_open()
    return select(tasks.c.id.label("task"), STATE, STATE_KEY).where(kept)


def live_uuids(done: str, since: float | BindParameter[Any]) -> Select[Any]:
    """The UUIDs of the live Tasks (`live`)."""
    return select(tasks.c.uuid).where(live(done, since))


def spend_tasks(keys: Collection[str]) -> Select:
    """The key, UUID, spend cell fields and finish of each of `keys`."""
    return select(
        tasks.c.id.label("key"), tasks.c.uuid, tasks.c.kind, tasks.c.size, tasks.c.labels, tasks.c.completed_on
    ).where(tasks.c.id.in_(keys))


def spend_tasks_of(uuids: Collection[str]) -> Select:
    """`spend_tasks` of the tasks with `uuids`."""
    return select(
        tasks.c.id.label("key"), tasks.c.uuid, tasks.c.kind, tasks.c.size, tasks.c.labels, tasks.c.completed_on
    ).where(tasks.c.uuid.in_(uuids))


def unweighed(recent: datetime) -> CompoundSelect:
    """The id of each Task that finished at or after `recent`, of one that finished at any time with spend and neither
    stored spend weights nor a record, and of one whose weights count another finish than its row holds."""
    unstored = and_(
        ~exists().where(spend_weights.c.task_id == tasks.c.uuid),
        ~exists().where(spend_records.c.task_id == tasks.c.uuid),
    )
    spent = exists().where(
        machine_events.c.task_id == tasks.c.uuid, task_spend.c.machine_event_id == machine_events.c.id
    )
    lately = select(tasks.c.id).where(
        or_(tasks.c.completed_on >= recent, and_(tasks.c.completed_on.is_not(None), unstored, spent))
    )
    moved = select(tasks.c.id).join(spend_weights, spend_weights.c.task_id == tasks.c.uuid)
    return lately.union(moved.where(tasks.c.completed_on.is_distinct_from(spend_weights.c.finished_on)))


def done_with_source(source: str, done: str) -> Select[Any]:
    """The ids of the Tasks in a done lane, archived or not, filed under `source`, in id order."""
    return select(tasks.c.id).where(tasks.c.source == source, _in_done(done)).order_by(tasks.c.id)


def filed_under(source_prefix: str, ids: Collection[str]) -> Select[Any]:
    """The ids among `ids` of the Tasks filed under a source opening with `source_prefix`."""
    named = func.json_each(json.dumps(list(ids))).table_valued("value")
    return select(tasks.c.id).where(
        tasks.c.id.in_(select(named.c.value)),
        tasks.c.source >= source_prefix,
        tasks.c.source < f"{source_prefix}\U0010ffff",
    )


def cited() -> Select[Any]:
    """The open Tasks with a `delivers` or `cites` link to any change, in id order."""
    return (
        select(tasks.c.id)
        .distinct()
        .join(task_links, task_links.c.task_id == tasks.c.uuid)
        .where(is_open(), task_links.c.role.in_(tuple(TaskLinkRole)))
        .order_by(tasks.c.id)
    )


def linking(ref: str) -> Select[Any]:
    """The Tasks, archived or not, with a `delivers` or `cites` link to the change `ref`, in id order."""
    linked = select(task_links.c.task_id).where(task_links.c.ref == ref, task_links.c.role.in_(tuple(TaskLinkRole)))
    return select(tasks.c.id).where(tasks.c.uuid.in_(linked)).order_by(tasks.c.id)


def drawing_stale_prs() -> Select[Any]:
    """The Tasks, archived or not, whose row draws a pull request open, or a card that holds no row `id`, in id order: a
    scan, for the pulls worker's start."""
    each = func.json_each(tasks.c.prs).table_valued("value")
    state, row = func.json_extract(each.c.value, "$.state"), func.json_extract(each.c.value, "$.id")
    drawn = select(1).select_from(each).where(or_(state == "OPEN", row.is_(None)))
    return select(tasks.c.id).where(drawn.exists()).order_by(tasks.c.id)


def citing(ref: str, any_case: bool = False) -> Select[Any]:
    """The open Tasks with a `delivers` or `cites` link to the change `ref`, in id order: a seek of the links' reference.

    `any_case` matches a `ref` someone typed, in either case, by reading every link instead.
    """
    return cited().where(func.lower(task_links.c.ref) == ref.lower() if any_case else task_links.c.ref == ref)


def citers(refs: Collection[str], done: str | None = None) -> Select[Any]:
    """The Tasks, archived or not, with a `cites` link to any of `refs`, matched exactly, in id order, less those in the
    `done` lane when given: a seek of the links' reference per ref."""
    linked = select(task_links.c.task_id).where(task_links.c.ref.in_(refs), task_links.c.role == TaskLinkRole.CITES)
    found = select(tasks.c.id).where(tasks.c.uuid.in_(linked)).order_by(tasks.c.id)
    return found if done is None else found.where(LANE.is_not(state_named(done)))


def _cold(done: str, since: float) -> ColumnElement[bool]:
    return and_(
        tasks.c.archived_on.is_(None),
        _in_done(done),
        tasks.c.updated_on < since,
        tasks.c.milestone_id.is_not(None),
    )


def milestone_done(done: str, since: float) -> Select[Any]:
    """How many Done Tasks each milestone holds that `live` leaves out: unarchived and last changed before `since`."""
    return select(MILESTONE, func.count()).where(_cold(done, since)).group_by(tasks.c.milestone_id).order_by(MILESTONE)


def cold_done(done: str, since: float, only: str | None = None) -> Select[Any]:
    """The Tasks `milestone_done` counts, each with its milestone; `only` limits them to one."""
    query = select(tasks.c.id, MILESTONE).where(_cold(done, since)).order_by(tasks.c.id)
    return query if only is None else query.where(tasks.c.id == only)


def snapshot(done: str, since: float, only: str | None = None) -> Select[Any]:
    """The live Tasks (`live`), in id order; `only` limits them to one."""
    query = select(*CARD).where(live(done, since)).order_by(tasks.c.id)
    return query if only is None else query.where(tasks.c.id == only)


def open_values(done: str, column: str) -> Select[Any, Any]:
    """The open Tasks' (`open_task`) ids, each with its `column` and nothing else, in id order."""
    joined = {
        "assignee": HOLDER,
        "dependencies": DEPENDENCIES,
        "start_criteria": START_CRITERIA,
        "milestone": MILESTONE,
    }
    value = joined[column] if column in joined else tasks.c[column]
    return select(tasks.c.id, value).where(open_task(done)).order_by(tasks.c.id)


def live_criteria(done: str, since: float, only: str | None = None) -> Select[Any]:
    """The live Tasks' Acceptance Criteria, in task and number order; `only` limits them to one Task's."""
    names = ("kind", "n", "text", "checked", "proof", "machine", "event")
    types = {"n": Integer, "checked": Boolean}
    items = (
        text(f"SELECT * FROM {CRITERION_ITEMS}")
        .columns(column("task_id", String), *(column(name, types.get(name, String)) for name in names))
        .subquery("items")
    )
    query = (
        select(tasks.c.id.label("task_id"), *(items.c[name] for name in names))
        .join(tasks, tasks.c.uuid == items.c.task_id)
        .where(live(done, since))
        .order_by(tasks.c.id, items.c.n)
    )
    return query if only is None else query.where(tasks.c.id == only)


def unblocked(done: str) -> ColumnElement[bool]:
    """Whether the Task has no dependency outside the done state of `done`: each one is a Task some row holds, so one that
    is neither archived nor done blocks it."""
    target = tasks.alias("target")
    blocked = (
        select(1)
        .select_from(task_waits.join(target, target.c.uuid == task_waits.c.depends_on_task_id))
        .where(
            task_waits.c.task_id == tasks.c.uuid,
            target.c.archived_on.is_(None),
            literal_column(lane_of('target."id"')).is_not(state_named(done)),
        )
    )
    return ~exists(blocked.correlate(tasks))


def since(seq: int, limit: int) -> Select[Any]:
    """The Tasks changed after stream position `seq`, archived ones included, oldest change first."""
    return select(*SUMMARY).where(tasks.c.seq > seq).order_by(tasks.c.seq).limit(limit)


def archived_count(milestone: str | None = None, label: str | None = None) -> Select[Any]:
    """How many Tasks are archived, of `milestone` and carrying `label` when given: one range of the archive index, which
    holds the labels, so a `label` alone reads no row of the table."""
    query = select(func.count()).where(tasks.c.archived_on.is_not(None))
    if label is not None:
        # `instr` picks the lists worth parsing far faster than `json_each` reads every one: a list carrying `label` holds
        # it quoted as it is, or holds a backslash, however its JSON writer escaped it
        quoted, escape = func.instr(tasks.c.labels, f'"{label}"'), func.instr(tasks.c.labels, "\\")
        query = query.where(or_(quoted > 0, escape > 0))
        each = func.json_each(tasks.c.labels).table_valued("value")
        query = query.where(select(each.c.value).where(each.c.value == label).exists())
    named = select(milestones.c.id).where(milestones.c.key == milestone).scalar_subquery()
    return query if milestone is None else query.where(tasks.c.milestone_id == named)


def archived_ids(since: float | None = None) -> Select[Any]:
    """The ids of every archived Task, or of those archived at or after `since`: one range of an archive index."""
    query = select(tasks.c.id).where(tasks.c.archived_on.is_not(None))
    return query if since is None else query.where(tasks.c.archived_on >= since)


def archived_since(since: float) -> Select[Any]:
    """How many Tasks of the Archived lane were archived at or after `since`: one range of the archive-time index."""
    return select(func.count()).where(tasks.c.archived_on >= since, _holds(Role.FINAL))


def settled_done(done: str, since: float, only: str | None = None) -> Select[Any]:
    """The Done Tasks completed or archived at or after `since`, unordered, with the columns a `settled` entry draws;
    `only` limits them to one."""
    entry = (ID, _key_of(LANE, "state"), tasks.c.updated_on, tasks.c.title, MILESTONE, tasks.c.labels)
    return _settled(done, since, only, *entry, tasks.c.kind, tasks.c.size, tasks.c.model, tasks.c.effort)


def settled_ids(done: str, since: float) -> Select[Any]:
    """The ids of the Done Tasks `settled_done` reads, without their summaries."""
    return _settled(done, since, None, tasks.c.id)


def _settled(done: str, since: float, only: str | None, *columns: Any) -> Select[Any]:
    # one range of an index each: a Task last changed no earlier than it was completed, so `ix_tasks_live_set` serves
    # the unarchived side, and an `ORDER BY id` would trade either for a walk of every id
    live = select(tasks.c.id).where(
        tasks.c.archived_on.is_(None),
        _in_done(done),
        tasks.c.updated_on >= since,
        tasks.c.completed_on >= since,
    )
    shelved = select(tasks.c.id).where(tasks.c.archived_on >= since, _in_done(done))
    query = select(*columns).where(tasks.c.id.in_(union_all(live, shelved)))
    return query if only is None else query.where(tasks.c.id == only)


def titled(ids: Collection[str] | None = None) -> Select[Any]:
    """One row holding the JSON array of each Task's id, title, milestone, labels, kind and size, archived ones included;
    `ids` limits them to those Tasks, each one a primary-key seek. One row, since SQLite releases the interpreter at each
    row: a row a Task made a reader beside busy threads wait for them once a Task."""
    fields = {
        "id": tasks.c.id,
        "title": tasks.c.title,
        "milestone": func.nullif(MILESTONE, ""),
        "labels": func.json(tasks.c.labels),
        "kind": tasks.c.kind,
        "size": tasks.c.size,
    }
    query = select(func.json_group_array(func.json_object(*(part for field in fields.items() for part in field))))
    return query if ids is None else query.where(tasks.c.id.in_(ids))


def dependencies_of(ids: Collection[str]) -> Select[Any]:
    """The id and dependencies of each Task `ids` names in any case, archived ones included, each one an index seek."""
    return select(ID, DEPENDENCIES).where(func.lower(tasks.c.id).in_([task.lower() for task in ids]))
