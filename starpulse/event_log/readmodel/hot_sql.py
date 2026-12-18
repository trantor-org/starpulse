"""The read model's hot reads as fixed SQL, run by `Connection.exec_driver_sql` (`fixed_sql`), so a cold worker's first
request builds and compiles no statement.

The tests run each beside the SQLAlchemy statement it replaced, on a seeded store: the same rows, the same indexes.
"""

from collections import namedtuple
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from typing import Any

from pydantic_core import to_json
from sqlalchemy import JSON, Boolean, ColumnElement

from starpulse.contracts.tiers import DEFAULT_TIER, OVERRIDE
from starpulse.event_log.readmodel.queries import (
    ARCHIVED_OWNER,
    CARD,
    DEPENDENCY_MARKS,
    SUMMARY,
    dependency_keys,
    names_task,
)
from starpulse.event_log.readmodel.rows import ARCHIVED_SQL
from starpulse.event_log.readmodel.tables import criteria, dependencies, tasks
from starpulse.event_log.store.board_tables import TASK_MACHINE, machine_states, machines
from starpulse.event_log.tables import UtcDateTime, epoch_sql, iso_epoch_sql, iso_sql, pull_requests, stored, task_links

#: A card's selection: each field's response key, name and, for an object or a list of them, its own selection.
Shape = tuple[tuple[str, str, "Shape | None"], ...]

_T = f'"{tasks.name}"'
_STATES = f'"{machine_states.name}"'


def _state_id(key: str) -> str:
    """The id of the Board machine's state whose key the parameter `key` binds, null when it names none."""
    return (
        f'(SELECT s."id" FROM {_STATES} AS s JOIN "{machines.name}" AS m ON m."id" = s."machine_id" '
        f'WHERE m."name" = :machine AND s."key" = :{key})'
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


_DONE = _state_id("done")


def done_params(done: str) -> dict[str, str]:
    """The parameters of the SQL that names the done state (`_DONE`)."""
    return {"done": done, "machine": TASK_MACHINE}


def _column(field: str, table: str = _T) -> str:
    """The stored column of the Task model's `field`, of the tasks table or the alias `table`."""
    return f'{table}."{tasks.c[field].name}"'


def _named(field: str) -> str:
    """`_column`, selected under the field's name; a milestone as the key its id names, empty when the Task names none."""
    if field == "archived":
        return f'{ARCHIVED_SQL} AS "archived"'
    if field == "milestone":
        return f"coalesce({_milestone_key()}, '') AS \"milestone\""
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
        return f'{DEPENDENCY_MARKS} AS "dependency_kinds"'
    return f'{_column(field)} AS "{field}"'


def _q(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


#: Whether the Task has no dependency outside the done lanes: each one is a Task some row holds (a foreign key), so one
#: that is neither archived nor done blocks it.
_UNBLOCKED = (
    f'NOT EXISTS (SELECT 1 FROM "{dependencies.name}" JOIN {_T} AS target ON target."id" = "{dependencies.name}"."depends_on_task_id" '
    f'WHERE "{dependencies.name}"."task_id" = {_column("uuid")} AND target."archived_at" IS NULL AND (target."state_id" IS NOT {_DONE}))'
)
#: The live Tasks: unarchived, and either outside the done lanes or changed at or after the bound `since`. The partial
#: index `ix_tasks_live_set` on `(state_id, updated_at)` serves it.
_LIVE = f'{_T}."archived_at" IS NULL AND (({_T}."state_id" IS NOT {_DONE}) OR {_T}."updated_at" >= :since)'

_READY = f'SELECT {_column("id")} FROM {_T} WHERE {_T}."archived_at" IS NULL AND {_T}."state_id" = {_state_id("state")} AND {_UNBLOCKED}'
_READY_ONE = f"{_READY} AND {_column('id')} = :only ORDER BY {_column('id')}"
_READY_ALL = f"{_READY} ORDER BY {_column('id')}"


def ready(only: bool = False) -> str:
    """The ids of unarchived Tasks in the bound `state` that are unblocked by the done lanes (`done_params`), in id order;
    with `only`, just the bound `only` Task's id when it is one."""
    return _READY_ONE if only else _READY_ALL


#: The stream position of the newest change, one seek on the `seq` index; null when no Task has one.
POSITION = f"SELECT max({_column('seq')}) FROM {_T}"
#: Every link of the Task with the bound UUID, of any role, oldest first.
LINKS = f'SELECT "role", "ref", "requested_by", {epoch_sql('"at"')} AS "at" FROM "{task_links.name}" WHERE "task_id" = ? ORDER BY "at", "ref"'


def finished(ids: Collection[str], done: str) -> tuple[str, dict[str, Any]]:
    """The ids among `ids` of Tasks archived or in a done lane, each one a primary-key seek: the SQL and its parameters."""
    params: dict[str, Any] = done_params(done)
    settled = f"{_column('archived_at')} IS NOT NULL OR {_column('state_id')} = {_DONE}"
    return f"SELECT {_column('id')} FROM {_T} WHERE {_in_ids(ids, params)} AND ({settled})", params


def dependents(ids: Collection[str], done: str, since: float) -> tuple[str, dict[str, Any]]:
    """The ids of the live Tasks that list a Task `ids` name, an id of any case, as a dependency, in id order: the SQL and
    its parameters."""
    params: dict[str, Any] = {**done_params(done), "since": stored(since)}
    named = {f"id{n}": name.lower() for n, name in enumerate(ids)}
    params.update(named)
    link = f'"{dependencies.name}"'
    return (
        f'SELECT DISTINCT {_column("id")} FROM {_T} JOIN {link} ON {link}."task_id" = {_column("uuid")} '
        f'JOIN {_T} AS target ON {_column("uuid", "target")} = {link}."depends_on_task_id" '
        f"WHERE {_LIVE} AND lower({_column('id', 'target')}) IN ({', '.join(f':{name}' for name in named)}) "
        f"ORDER BY {_column('id')}"
    ), params


def stored_prs(ids: Collection[str]) -> tuple[str, dict[str, Any]]:
    """The id and `prs` of each of the Tasks `ids`: the SQL and its parameters."""
    params: dict[str, Any] = {}
    return f"SELECT {_named('id')}, {_named('prs')} FROM {_T} WHERE {_in_ids(ids, params)}", params


def _float(column: str) -> str:
    """The column as a JSON value: SQLite renders a REAL to 15 digits, so a float is printed to the 17 that round-trip it."""
    return f"json(CASE WHEN ({column} IS NULL) THEN 'null' ELSE printf('%!.17g', {column}) END)"


#: A session id as `machine_fold.title_of` reads one, as a GLOB.
_SESSION = _q("-".join("[0-9a-f]" * length for length in (8, 4, 4, 4, 12)))
#: Each `MachineTask` field of a machine row but `trail`, over the columns `read_model` reads one by.
_MACHINE_ROW = {
    "machine": '"machine"',
    "id": '"task"',
    "task": '"task"',
    "title": f'CASE WHEN "task" GLOB {_SESSION} THEN "machine" ELSE "task" END',
    "model": "''",
    "state": '"state"',
    "steps": '"steps"',
    "active": iso_sql('"active_at"'),
}


def _trail(shape: Shape, newest: int | None, after: float | None = None) -> str:
    # `->` keeps the stored text, so a float keeps its digits.
    step = _keyed(
        shape, lambda name: iso_epoch_sql("(step.value ->> '$.at')") if name == "at" else f"step.value -> {_q(name)}"
    )
    cuts = [] if newest is None else [f'step.key >= json_array_length("trail") - {int(newest)}']
    cuts += [] if after is None else [f"(step.value ->> '$.at') >= {float(after)!r}"]
    kept = f" WHERE {' AND '.join(cuts)}" if cuts else ""
    return f'json((SELECT json_group_array({step} ORDER BY step.key) FROM json_each("trail") AS step{kept}))'


def machine_rows(shape: Shape, newest: int | None, after: float | None = None) -> str:
    """The aggregate that joins machine rows by commas in task order, each the JSON object of `shape` with its trail cut
    to the `newest` steps and to those at or after `after`."""
    pairs = (f"{_q(key)}, {_trail(sub, newest, after) if sub else _MACHINE_ROW[name]}" for key, name, sub in shape)
    written = f"json_object({', '.join(pairs)})"
    return f"group_concat({written}, ',' ORDER BY \"task\")"


def _keyed(shape: Shape, value: Callable[[str], str]) -> str:
    return "json_object(" + ", ".join(f"{_q(key)}, {value(name)}" for key, name, _ in shape) + ")"


def _at(cell: str, path: str, text: bool = False) -> str:
    """`cell`'s JSON value at `path`: JSON (`->`), or with `text` its SQL value (`->>`)."""
    return f"{cell} {'->>' if text else '->'} {_q(path)}"


def _text(name: str) -> str:
    return f"coalesce({_column(name)}, '')"


def _card_criteria(shape: Shape) -> str:
    # rows already in key order: the aggregate's own ORDER BY sorts each card's again
    checked = "CASE WHEN anon_1.checked THEN json('true') ELSE json('false') END"
    item = _keyed(shape, {"kind": "anon_1.kind", "text": "anon_1.text", "checked": checked}.__getitem__)
    rows = (
        f'SELECT "kind", "text", "checked" FROM "{criteria.name}" '
        f'WHERE "task_id" = {_column("uuid")} AND "kind" = \'ac\' ORDER BY "n"'
    )
    return f"(SELECT json_group_array({item}) FROM ({rows}) AS anon_1)"


def _pull_files() -> str:
    """The paths the pull store's record says `pull`, one pull request a row holds, changes; the row does not hold them."""
    table = f'"{pull_requests.name}"'
    return (
        f"json((SELECT {table}.\"detail\" -> '$.files' FROM {table} "
        f'WHERE {table}."repo" = {_at("pull.value", "$.repo", text=True)} '
        f'AND {table}."number" = {_at("pull.value", "$.number", text=True)}))'
    )


def _card_prs(shape: Shape) -> str:
    item = _keyed(shape, lambda name: _pull_files() if name == "files" else _at("pull.value", f"$.{name}"))
    return (
        f'json((SELECT json_group_array({item} ORDER BY pull."key") '
        f"FROM json_each(coalesce({_T}.\"prs\", '[]')) AS pull))"
    )


def _card_frozen(shape: Shape) -> str:
    frozen = _column("frozen")
    held = f"(json_type({frozen}) = 'object' AND {frozen} != '{{}}')"
    return f"CASE WHEN {held} THEN {_keyed(shape, lambda name: _at(frozen, f'$.{name}'))} END"


def _card_ref(key: str, shape: Shape) -> str:
    """The item `key` names as a `Ref`."""
    return _keyed(shape, {"id": key, "key": key}.__getitem__)


def _milestone_key() -> str:
    return f'(SELECT "key" FROM "milestones" WHERE "id" = {_T}."milestone_id")'


def _card_milestone(shape: Shape) -> str:
    key = _milestone_key()
    return f"CASE WHEN ({key} IS NULL) THEN NULL ELSE {_card_ref(key, shape)} END"


def _card_dependencies(shape: Shape) -> str:
    """The dependencies as the `dependencies` resolver draws them: a marked one is an incident's, and a mark whose
    dependency an archive removed is listed last."""
    text, held, marks = "dependency.value", dependency_keys(_column("uuid")), _column("dependency_kinds")
    source = f"(SELECT json_extract(mark.value, '$.source') FROM json_each({marks}) AS mark WHERE mark.key = {text})"
    fixed = {
        "kind": f"CASE WHEN {source} IS NULL THEN 'TASK' ELSE 'INCIDENT' END",
        "criterion": "NULL",
        "question": "NULL",
        "source": source,
        # one an archive removed has no row, and is done
        "done": f'json(CASE WHEN coalesce((SELECT d."done" FROM "{dependencies.name}" AS d JOIN {_T} AS target '
        f'ON target."id" = d."depends_on_task_id" WHERE d."task_id" = {_column("uuid")} AND target."key" = {text}), '
        "1) THEN 'true' ELSE 'false' END)",
    }

    def part(name: str, sub: Shape | None) -> str:
        return _card_ref(text, sub or ()) if name == "task" else fixed[name]

    item = "json_object(" + ", ".join(f"{_q(key)}, {part(name, sub)}" for key, name, sub in shape) + ")"
    entries = (
        f'SELECT named."value" AS "value", named."key" AS "n" FROM json_each({held}) AS named UNION ALL '
        f'SELECT gone."key", 1000000 FROM json_each({marks}) AS gone '
        f'WHERE gone."key" NOT IN (SELECT "value" FROM json_each({held}) AS still) '
        f"AND {names_task('gone."key"', ARCHIVED_OWNER)}"
    )
    return (
        f'json((SELECT json_group_array({item} ORDER BY dependency."n", dependency."value") '
        f"FROM ({entries}) AS dependency))"
    )


#: The SQL of each scalar card field as JSON, read as `summary_agent`, `read_model_detail` and the `Task` resolvers draw it.
_PLAIN: dict[str, str] = {
    "id": _column("id"),
    "uuid": _column("uuid"),
    "key": _column("id"),
    "title": _column("title"),
    "state": _key_of(_column("state_id")),
    "impact": _text("impact"),
    "urgency": _text("urgency"),
    "source": _text("source"),
    "tier": f"CASE WHEN {_column('tier')} = {_q(OVERRIDE)} THEN {_q(OVERRIDE)} WHEN {_column('type')} = 'bug' THEN 'bug' "
    f"WHEN {_column('kind')} = 'decide' THEN 'decide' ELSE {_q(DEFAULT_TIER)} END",
    "assignee": _column("assignee"),
    "labels": f"json({_column('labels')})",
    "type": _column("type"),
    "kind": _column("kind"),
    "size": _column("size"),
    "mode": _column("mode"),
    "workable": f"json(CASE WHEN ({_UNBLOCKED}) THEN 'true' ELSE 'false' END)",
    "created": iso_sql(_column("created_at")),
    "entered": iso_sql(_column("entered_at")),
    "description": f"coalesce({_column('description')}, '')",
    "previousLane": _key_of(_column("previous_id")),
    "phase": _key_of(_column("phase_id")),
    "substate": _key_of(_column("substate_id")),
    "aliases": f"json({_column('aliases')})",
    "startCriteria": f"json({_column('start_criteria')})",
    "ask": f"json(nullif({_column('ask')}, '{{}}'))",
    "released": f"json({_column('released')})",
    "follows": _text("follows"),
    "followsKey": f"nullif({_column('follows')}, '')",
    "resumeHeld": (
        f"json(CASE WHEN ({_at(_column('actor_memory'), '$.resume_held', text=True)}) THEN 'true' ELSE 'false' END)"
    ),
    "replyOwed": f"json({_at(_column('actor_memory'), '$.reply_owed')})",
    "updatedAt": iso_sql(_column("updated_at")),
}
#: The SQL of each object card field as JSON, from the selection of it.
_OBJECTS: dict[str, Callable[[Shape], str]] = {
    "criteria": _card_criteria,
    "prs": _card_prs,
    "frozen": _card_frozen,
    "milestone": _card_milestone,
    "dependencies": _card_dependencies,
}
#: Every card field `cards` writes; an object one takes a selection of fields its stored JSON holds.
CARD_JSON = frozenset({*_PLAIN, *_OBJECTS})


#: A row of `cards`: the card alone, or with `parts` the card and its row parts.
CardText = namedtuple("CardText", "card")
CardRow = namedtuple(
    "CardRow", "card id lane ask assignee kind size model effort awaited resume_held slot_wanted skill substate"
)


def _card_row(shape: Shape, parts: bool, overrides: Mapping[str, str] = MappingProxyType({})) -> tuple[str, list[str]]:
    """A card's JSON object of `shape` (`overrides` writes a field of its own) and the columns of its Task: its `id`,
    and with `parts` the row parts the feed draws the rest of its fields from, as `CardRow` names them."""
    values = {
        name: overrides.get(name) or (_OBJECTS[name](sub or ()) if name in _OBJECTS else _PLAIN[name])
        for _, name, sub in shape
    }
    card = "json_object(" + ", ".join(f"{_q(key)}, {values[name]}" for key, name, _ in shape) + ")"
    columns = [_column("id")]
    if parts:
        live = f"{_column('archived_at')} IS NULL"  # an archived card draws no lane's session or ask
        attention = f"{live} AND {_column('state_id')} = {_state_id('attention')}"
        columns += [
            f"CASE WHEN {live} THEN coalesce({_key_of(_column('state_id'))}, '') END",  # null: archived
            f"CASE WHEN ({attention}) THEN nullif({_column('ask')}, '{{}}') END",
            _column("assignee"),
            _column("kind"),
            _column("size"),
            _column("model"),
            _column("effort"),
            # `|| ''` keeps a JSON value the text it is: json_array would else embed it
            *(
                f"({_at(_column('actor_memory'), f'$.{name}')}) || ''"
                for name in ("awaited", "resume_held", "slot_wanted")
            ),
            f"CASE WHEN {live} THEN {_skill_of(_column('skill_id'))} END",
            _key_of(_column("substate_id")),
        ]
    return card, columns


@lru_cache(maxsize=32)  # a string per selection; a client picks the selection, so the memo is bounded
def cards(shape: Shape, parts: bool = False, only: bool = False) -> str:
    """The live Tasks (`_LIVE`: the bound `since`, the done lanes of `done_params`) as one row, since the driver drops
    Python's lock around every row it steps: their cards' JSON texts joined by U+001E, which JSON text holds only
    escaped, and a JSON array of one array per Task, both in one unspecified order. A card is an object of `shape`'s
    fields (`CARD_JSON`) under their response keys; a Task's array is `_card_row`'s. `ask` is the stored ask's JSON of a
    Task in the bound `attention` lane. With `only`, just those whose id the bound JSON array `only` holds."""
    card, columns = _card_row(shape, parts)
    where = f"{_LIVE} AND {_column('id')} IN (SELECT value FROM json_each(:only))" if only else _LIVE
    return f"SELECT group_concat({card}, char(30)), json_group_array(json_array({', '.join(columns)})) FROM {_T} WHERE {where}"


#: Whether the Task depends on any: most of a page do not, and each list built for none costs as much as a real one.
_DEPENDS = f'EXISTS (SELECT 1 FROM "{dependencies.name}" WHERE "task_id" = {_column("uuid")})'
#: Those of its dependencies that no longer block it: each archived or done.
_FINISHED = (
    f'SELECT json_group_array(target."key" ORDER BY d."n") FROM "{dependencies.name}" AS d '
    f'JOIN {_T} AS target ON target."id" = d."depends_on_task_id" WHERE d."task_id" = {_column("uuid")} '
    f'AND (target."archived_at" IS NOT NULL OR target."state_id" IS {_DONE})'
)
#: The Task-list fields written another way than a card's: an archived Task is never workable and draws no phase, a lane
#: the machine lacks keeps its label, and a milestone is its key alone.
_SUMMARY_JSON = {
    "state": f"coalesce({_key_of(_column('state_id'))}, '')",
    "phase": f"CASE WHEN {_column('archived_at')} IS NULL THEN {_key_of(_column('phase_id'))} END",
    "substate": f"CASE WHEN {_column('archived_at')} IS NULL THEN {_key_of(_column('substate_id'))} END",
    "workable": f"json(CASE WHEN {_column('archived_at')} IS NULL AND ({_UNBLOCKED}) THEN 'true' ELSE 'false' END)",
    "milestone": _milestone_key(),
    "finishedDependencies": f"CASE WHEN {_DEPENDS} THEN json(({_FINISHED})) ELSE json_array() END",
    "rel": f"json_object('pull_requests', json({_column('prs')}))",
    "completeTime": iso_sql(_column("completed_at")),
    "archiveTime": iso_sql(_column("archived_at")),
    # the closed stays in the lane the Task is in now, which the stay it is in is not among
    "stateTime": f"json(coalesce({_column('state_times')} -> ('$.\"' || {_key_of(_column('state_id'))} || '\"'), "
    """'{"seconds":0.0,"stays":0}'))""",
}
#: The Task-list fields no card writes.
SUMMARY_ONLY = frozenset({"finishedDependencies", "rel", "completeTime", "archiveTime", "stateTime"})


@dataclass(frozen=True)
class Selection:
    """Which Tasks a Task list keeps: every field named must hold, and None names none. `states` are state keys, `pull`
    the change ref a `delivers` or `cites` link names, `holders` the assignees kept, and `finished` the earliest a done Task may have entered its
    done lane, which also reaches the archived Tasks changed since. `completed` and `shelved` are the earliest a Task may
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
    finished: float | None = None
    completed: float | None = None
    shelved: float | None = None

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
    keys = " UNION ALL ".join(f"SELECT {_column('id')} FROM {_T} WHERE {side}" for side in sides)
    return f"{_column('id')} IN ({keys})"


def _timed_sides(selection: Selection) -> list[str]:
    """The conditions on the live and archived Tasks `completed` or `shelved` can keep, each one range of an index: a
    Task last changed no earlier than it was completed."""
    if selection.shelved is not None:
        kept = f"{_column('archived_at')} IS NOT NULL AND {_column('archived_at')} >= :shelved"
        return [] if selection.archived is False else [kept]
    changed = f"{_column('updated_at')} >= :completed"
    live = f"{_column('archived_at')} IS NULL AND {_column('state_id')} = {_DONE} AND {changed}"
    gone = f"{_column('archived_at')} IS NOT NULL AND {changed}"
    return {True: [gone], False: [live], None: [live, gone]}[selection.archived]


def _scope(selection: Selection) -> str:
    if _timed(selection):
        return _union(_timed_sides(selection))
    changed = "" if selection.finished is None else f" AND {_column('updated_at')} >= :finished"
    archived = f"{_column('archived_at')} IS NOT NULL{changed}"
    if selection.archived:
        return archived
    if selection.archived is None and selection.ids is not None:
        return f"(({_LIVE}) OR ({archived}))"
    if selection.finished is None:
        return _LIVE
    return _union(_finished_sides(selection))


def _finished_sides(selection: Selection) -> list[str]:
    """The conditions on the live and, unless `selection` refuses them, the archived Tasks finished since `:finished`: a
    Task entered its lane no later than it last changed, so each side is one range of an index, never every row."""
    changed = f"{_column('updated_at')} >= :finished"
    done = (
        f"{_column('archived_at')} IS NULL AND {_column('state_id')} = {_DONE} "
        f"AND {_column('updated_at')} >= :since AND {changed}"
    )
    return [done] if selection.archived is False else [done, f"{_column('archived_at')} IS NOT NULL AND {changed}"]


def _selected(selection: Selection) -> tuple[list[str], dict[str, Any]]:
    """The conditions `selection` puts on a Task and the parameters they bind besides `since` and `done_params`."""
    where, params = [_scope(selection)], {}
    if selection.ids is not None:
        where.append(f"{_column('id')} IN (SELECT value FROM json_each(:ids))")
        params["ids"] = to_json(list(selection.ids)).decode()
    if selection.states is not None:
        where.append(
            f'{_column("state_id")} IN (SELECT s."id" FROM {_STATES} AS s JOIN "{machines.name}" AS m '
            'ON m."id" = s."machine_id" WHERE m."name" = :machine AND s."key" IN (SELECT value FROM json_each(:states)))'
        )
        params["states"] = to_json(list(selection.states)).decode()
    if selection.finished is not None:
        where.append(f"{_column('state_id')} = {_DONE} AND {_column('entered_at')} >= :finished")
        params["finished"] = stored(selection.finished)
    if selection.completed is not None:
        where.append(f"{_column('completed_at')} >= :completed")
        params["completed"] = stored(selection.completed)
    if selection.shelved is not None:
        params["shelved"] = stored(selection.shelved)
    if selection.label is not None:
        where.append(f"EXISTS (SELECT 1 FROM json_each({_column('labels')}) WHERE value = :label)")
        params["label"] = selection.label
    if selection.milestone is not None:
        where.append(f'{_column("milestone_id")} = (SELECT "id" FROM "milestones" WHERE "key" = :milestone)')
        params["milestone"] = selection.milestone
    if selection.holders is not None:
        where.append(f"{_column('assignee')} IN (SELECT value FROM json_each(:holders))")
        params["holders"] = to_json(list(selection.holders)).decode()
    if selection.source is not None:
        where.append(f"{_text('source')} = :source")
        params["source"] = selection.source
    if (q := selection.q) is not None:
        held = f"instr({_lowered('{}', q)}, :q) > 0"
        labelled = f"EXISTS (SELECT 1 FROM json_each({_column('labels')}) WHERE {held.format('value')})"
        if q.isascii() and not {'"', "\\"} & set(q):  # the list's text holds such a needle as it is: parse only a hit
            labelled = f"{held.format(_column('labels'))} AND {labelled}"
        where.append(f"({held.format(_column('id'))} OR {held.format(_column('title'))} OR {labelled})")
        params["q"] = q.lower()
    if selection.pull is not None:  # someone typed it, so it matches in either case; only unarchived Tasks cite
        where.append(
            f'{_column("archived_at")} IS NULL AND {_column("uuid")} IN (SELECT "task_id" FROM "{task_links.name}" '
            "WHERE lower(\"ref\") = :pull AND \"role\" IN ('delivers', 'cites'))"
        )
        params["pull"] = selection.pull.lower()
    return where, params


def _summary_dependencies(shape: Shape) -> str:
    asked = next((sub for _, name, sub in shape if name == "dependencies"), None)
    return f"CASE WHEN {_DEPENDS} THEN {_card_dependencies(asked or ())} ELSE json_array() END"


def page(shape: Shape, selection: Selection, after: tuple[float, str] | None) -> tuple[str, dict[str, Any]]:
    """The first `:limit` Tasks `selection` keeps past `after` (the last page's final `updated_at` and id), as `cards`
    writes them with their parts and each one's `updated_at` last, in no order: the SQL and the parameters it binds besides `since`,
    `attention`, `limit` and `done_params`."""
    where, params = _selected(selection)
    order = _column("id")
    if selection.newest_first:
        order = f"{_column('updated_at')} DESC, {order}"
    if after is not None:
        past = f"{_column('id')} > :after"
        if selection.newest_first:
            at = _column("updated_at")
            past = f"{at} <= :after_at AND ({at} < :after_at OR {past})"  # the first term is the index's seek
            params["after_at"] = stored(after[0])
        where.append(past)
        params["after"] = after[1]
    card, columns = _card_row(shape, True, {**_SUMMARY_JSON, "dependencies": _summary_dependencies(shape)})
    keys = f"SELECT {_column('id')} FROM {_T} WHERE {' AND '.join(where)} ORDER BY {order} LIMIT :limit"
    row = f"json_array({', '.join(columns)}, {_float(epoch_sql(_column('updated_at')))})"  # whole: the order and the cursor
    return (
        f"SELECT group_concat({card}, char(30)), json_group_array({row}) FROM {_T} WHERE {_column('id')} IN ({keys})",
        params,
    )


def count(selection: Selection) -> tuple[str, dict[str, Any]]:
    """How many Tasks `selection` keeps: the SQL and the parameters it binds besides `since` and `done_params`."""
    where, params = _selected(selection)
    scopes = where[:1]
    if selection.ids is None and _timed(selection):
        scopes = _timed_sides(selection) or scopes
    elif selection.ids is None and selection.finished is not None and selection.archived is None:
        # counted a side at a time, the archived one from its index alone: through `id IN (...)` every match's row is read
        scopes = _finished_sides(selection)
    counts = " + ".join(f"(SELECT count(*) FROM {_T} WHERE {' AND '.join([scope, *where[1:]])})" for scope in scopes)
    return f"SELECT {counts}", params


#: A criterion whole, as `listed` reads it.
_CRITERION: Shape = (("kind", "kind", None), ("text", "text", None), ("checked", "checked", None))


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
    return _float(epoch_sql(cell)) if isinstance(column.type, UtcDateTime) else cell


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
        selected.append(f"({_UNBLOCKED}) AS ready")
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


def archived(
    before: float | None,
    limit: int | None,
    milestone: str | None = None,
    ids: Collection[str] | None = None,
    since: float | None = None,
    offset: int = 0,
    label: str | None = None,
    described: bool = False,
) -> tuple[str, dict[str, Any]]:
    """The archived Tasks changed before `before` (None: any time), newest first: one range of the
    archive index; `milestone` keeps those of that milestone, `ids` those it names, `since` those changed at or after
    it and `label` those carrying it; `described` adds each one's description. A page (`limit` after `offset`) orders by the index alone, so it sorts none and
    reads on only until that many match past the earlier ones; a read of every one breaks a tie by id. They come as
    one JSON array in one row: `sqlite3` gives up the GIL at every step, and a server's busy threads hand it back late."""
    params: dict[str, Any] = {}
    where = [f"{_column('archived_at')} IS NOT NULL"]
    if milestone is not None:
        where.append(f'{_column("milestone_id")} = (SELECT "id" FROM "milestones" WHERE "key" = :milestone)')
        params["milestone"] = milestone
    if ids is not None:
        where.append(_in_ids(ids, params))
    if since is not None:
        where.append(f"{_column('updated_at')} >= :since")
        params["since"] = stored(since)
    if label is not None:
        # the prefilter `queries.archived_count` explains
        where.append(f"(instr({_column('labels')}, :quoted) > 0 OR instr({_column('labels')}, '\\') > 0)")
        params["quoted"] = f'"{label}"'
        where.append(f"EXISTS (SELECT 1 FROM json_each({_column('labels')}) WHERE value = :label)")
        params["label"] = label
    if before is not None:
        where.append(f"{_column('updated_at')} < :before")
        params["before"] = stored(before)
    order = f"{_column('updated_at')} DESC"
    if limit is None:
        order += f", {_column('id')}"
    else:
        params["limit"], params["offset"] = limit, offset
    columns = (*SUMMARY, tasks.c.description) if described else SUMMARY
    selected = ", ".join(_named(str(column.key)) for column in columns)
    page = "" if limit is None else " LIMIT :limit OFFSET :offset"
    rows = f"SELECT {selected} FROM {_T} WHERE {' AND '.join(where)} ORDER BY {order}{page}"
    members = ", ".join(f"'{column.key}', {_json_value(column)}" for column in columns)
    # an outer aggregate keeps an ordered subquery's order: SQLite never flattens the two together
    return f"SELECT json_group_array(json_object({members})) FROM ({rows}) AS anon_2", params
