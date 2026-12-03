"""The statements that read the Task tables: each is one index seek or one bounded index range, never a table scan.

`ReadModel` runs them; the tests EXPLAIN them. Archived Tasks stay out of every live query by the `archived = 0`
predicate the partial indexes carry, so the cost of a read follows the live board, not the whole History.
"""

import json
from collections.abc import Callable, Collection
from functools import lru_cache
from typing import Any

from sqlalchemy import (
    JSON,
    BindParameter,
    Boolean,
    ColumnElement,
    Float,
    Integer,
    Select,
    String,
    and_,
    bindparam,
    case,
    cast,
    exists,
    false,
    func,
    literal,
    literal_column,
    null,
    or_,
    select,
    true,
    type_coerce,
)

from starpulse.contracts.tiers import DEFAULT_TIER
from starpulse.event_log.readmodel.tables import criteria, tasks
from starpulse.event_log.tables import pull_requests, task_links
from starpulse.machine_engine.model.board_lanes import done_lanes

SUMMARY = (
    tasks.c.id,
    tasks.c.seq,
    tasks.c.version,
    tasks.c.title,
    tasks.c.type,
    tasks.c.state,
    tasks.c.priority,
    tasks.c.milestone,
    tasks.c.assignee,
    tasks.c.previous,
    tasks.c.released,
    tasks.c.archived,
    tasks.c.labels,
    tasks.c.kind,
    tasks.c.size,
    tasks.c.mode,
    tasks.c.start_criteria,
    tasks.c.ask,
    tasks.c.created_at,
    tasks.c.entered_at,
    tasks.c.updated_at,
    tasks.c.uuid,
    tasks.c.aliases,
    tasks.c.actor_memory,
)


#: What a card on the page draws that a delta summary leaves out; `meta` carries the Task's profile.
CARD = (
    *SUMMARY,
    tasks.c.description,
    tasks.c.final_summary,
    tasks.c.dependencies,
    tasks.c.references,
    tasks.c.meta,
    tasks.c.phase,
    tasks.c.substate,
    tasks.c.skill,
)


def live(done: str, since: float | BindParameter[float]) -> ColumnElement[bool]:
    """The live Tasks: unarchived, and either outside the done lanes or changed at or after `since`.

    The partial index `ix_starpulse_tasks_live_set` on `(archived, state, updated_at)` serves it, so a Done Task
    changed before `since` costs the read nothing.
    """
    lane = func.lower(func.replace(tasks.c.state, " ", "_"))
    return and_(tasks.c.archived == false(), or_(lane.not_in(done_lanes(done)), tasks.c.updated_at >= since))


def held_states() -> Select[Any]:
    """The states unarchived Tasks hold, Done ones of any age included."""
    return select(tasks.c.state).where(tasks.c.archived == false()).distinct()


def live_uuids(done: str, since: float) -> Select[Any]:
    """The UUIDs of the live Tasks (`live`)."""
    return select(tasks.c.uuid).where(live(done, since))


def unarchived_uuids() -> Select[Any]:
    """The UUIDs of the unarchived Tasks, Done ones of any age included."""
    return select(tasks.c.uuid).where(tasks.c.archived == false())


def held_done(done: str) -> Select[Any]:
    """The ids of unarchived Done Tasks of any age, in id order."""
    lane = func.lower(func.replace(tasks.c.state, " ", "_"))
    return select(tasks.c.id).where(tasks.c.archived == false(), lane.in_(done_lanes(done))).order_by(tasks.c.id)


def finished(ids: Collection[str], done: str) -> Select[Any]:
    """The ids among `ids` of Tasks archived or in a done lane, each one a primary-key seek."""
    lane = func.lower(func.replace(tasks.c.state, " ", "_"))
    return select(tasks.c.id).where(tasks.c.id.in_(ids), or_(tasks.c.archived == true(), lane.in_(done_lanes(done))))


#: The `source` a Task was filed under, as `ix_starpulse_tasks_source` indexes it: the path is a literal, which a bound
#: parameter would not match.
SOURCE = func.json_extract(tasks.c.meta, literal_column("'$.source'"))


def done_with_source(source: str, done: str) -> Select[Any]:
    """The ids of the Tasks in a done lane, archived or not, filed under `source`, in id order."""
    lane = func.lower(func.replace(tasks.c.state, " ", "_"))
    return select(tasks.c.id).where(SOURCE == source, lane.in_(done_lanes(done))).order_by(tasks.c.id)


#: The task, role and reference of each link of `roles` the tasks of `uuids` hold, oldest first: one seek of the links'
#: primary key per task. Built once, so a read pays neither building the statement nor its cache key.
LINKED = (
    select(task_links.c.task, task_links.c.role, task_links.c.ref)
    .where(
        task_links.c.task.in_(bindparam("uuids", expanding=True)),
        task_links.c.role.in_(bindparam("roles", expanding=True)),
    )
    .order_by(task_links.c.at, task_links.c.ref)
)


def cited() -> Select[Any]:
    """The unarchived Tasks with a `delivers` or `cites` link to any change, in id order."""
    return (
        select(tasks.c.id)
        .distinct()
        .join(task_links, task_links.c.task == tasks.c.uuid)
        .where(tasks.c.archived == false(), task_links.c.role.in_(("delivers", "cites")))
        .order_by(tasks.c.id)
    )


def citing(ref: str) -> Select[Any]:
    """The unarchived Tasks with a `delivers` or `cites` link to the change `ref`, in id order: a seek of the links' reference."""
    return cited().where(task_links.c.ref == ref)


def _cold(done: str, since: float) -> ColumnElement[bool]:
    lane = func.lower(func.replace(tasks.c.state, " ", "_"))
    return and_(
        tasks.c.archived == false(), lane.in_(done_lanes(done)), tasks.c.updated_at < since, tasks.c.milestone != ""
    )


def milestone_done(done: str, since: float) -> Select[Any]:
    """How many Done Tasks each milestone holds that `live` leaves out: unarchived and last changed before `since`."""
    return (
        select(tasks.c.milestone, func.count())
        .where(_cold(done, since))
        .group_by(tasks.c.milestone)
        .order_by(tasks.c.milestone)
    )


def cold_done(done: str, since: float, only: str | None = None) -> Select[Any]:
    """The Tasks `milestone_done` counts, each with its milestone; `only` limits them to one."""
    query = select(tasks.c.id, tasks.c.milestone).where(_cold(done, since)).order_by(tasks.c.id)
    return query if only is None else query.where(tasks.c.id == only)


def snapshot(done: str, since: float, only: str | None = None) -> Select[Any]:
    """The live Tasks (`live`), in id order; `only` limits them to one."""
    query = select(*CARD).where(live(done, since)).order_by(tasks.c.id)
    return query if only is None else query.where(tasks.c.id == only)


def live_criteria(done: str, since: float, only: str | None = None) -> Select[Any]:
    """The live Tasks' Acceptance Criteria, in task and number order; `only` limits them to one Task's."""
    query = (
        select(tasks.c.id.label("task_id"), criteria.c.kind, criteria.c.text, criteria.c.checked)
        .join(tasks, tasks.c.uuid == criteria.c.task_uuid)
        .where(live(done, since), criteria.c.kind == "ac")
        .order_by(tasks.c.id, criteria.c.n)
    )
    return query if only is None else query.where(tasks.c.id == only)


def unblocked(done: str) -> ColumnElement[bool]:
    """Whether the Task has no dependency outside `done_lanes(done)`; a dependency with no row blocks too: it is a Task
    the board has not imported yet."""
    dependency = func.json_each(tasks.c.dependencies).table_valued("value").alias("dependency")
    target = tasks.alias("target")
    blocked = (
        select(1)
        .select_from(dependency.outerjoin(target, target.c.id == dependency.c.value))
        .where(
            or_(
                target.c.id.is_(None),
                and_(
                    target.c.archived == false(),
                    func.lower(func.replace(target.c.state, " ", "_")).not_in(done_lanes(done)),
                ),
            )
        )
    )
    return ~exists(blocked.correlate(tasks))


def ready(state: str, done: str, only: str | None = None) -> Select[Any]:
    """The ids of unarchived Tasks in `state` that are `unblocked`; with `only`, just that Task's id when it is one.

    `state` is a stored status (`Ready`) and `done` a lane id (`done`), as `lane_id` makes one.
    """
    ready_tasks = select(tasks.c.id).where(tasks.c.archived == false(), tasks.c.state == state, unblocked(done))
    return (ready_tasks if only is None else ready_tasks.where(tasks.c.id == only)).order_by(tasks.c.id)


@lru_cache(
    maxsize=32
)  # a statement per selection, `since` bound at each execute; a client picks it, so the memo is bounded
def listed(
    done: str, columns: frozenset[str], workable: bool, with_criteria: bool = False, scoped: bool = False
) -> Select[Any]:
    """The live Tasks (`live`, changed since the bound `since`), only those of the bound `ids` when `scoped`, as one JSON array, in id order, of an object a Task
    holding `columns` of its row and stored `prs`, whether it is `unblocked` as `ready` when `workable`, and its
    Acceptance Criteria in number order as `criteria` when `with_criteria`: a list reads only what its cards draw, and
    decodes one document, not each cell."""
    chosen = [column for column in (*CARD, tasks.c.prs) if column.name in columns]
    derived = [unblocked(done).label("ready")] if workable else []
    if with_criteria:
        derived.append(type_coerce(_card_criteria(_CRITERION), JSON).label("criteria"))
    where = live(done, bindparam("since", type_=Float))
    if scoped:
        where = and_(where, tasks.c.id.in_(bindparam("ids", expanding=True)))
    rows = select(*chosen, *derived).where(where).subquery()
    fields = [part for cell in rows.c for part in (cell.name, _json_value(cell))]
    return select(func.json_group_array(func.json_object(*fields)).aggregate_order_by(rows.c.id))


#: A card's selection: each field's response key, name and, for an object or a list of them, its own selection.
Shape = tuple[tuple[str, str, "Shape | None"], ...]


def _at(cell: ColumnElement[Any], path: str, text: bool = False) -> ColumnElement[Any]:
    """`cell`'s JSON value at `path`: JSON (`->`), or with `text` its SQL value (`->>`)."""
    return type_coerce(cell, String).op("->>" if text else "->")(literal(path))


def _lane(cell: ColumnElement[Any]) -> ColumnElement[Any]:
    return func.lower(func.replace(cell, " ", "_"))


def _keyed(shape: Shape, value: Callable[[str], ColumnElement[Any]]) -> ColumnElement[Any]:
    return func.json_object(*(part for key, name, _ in shape for part in (literal(key), value(name))))


def _meta_text(name: str) -> ColumnElement[Any]:
    return func.coalesce(_at(tasks.c.meta, f"$.{name}", text=True), "")


#: A criterion whole, as `listed` reads it.
_CRITERION: Shape = (("kind", "kind", None), ("text", "text", None), ("checked", "checked", None))


def _card_criteria(shape: Shape) -> ColumnElement[Any]:
    # rows already in key order: the aggregate's own ORDER BY sorts each card's again
    rows = (
        select(criteria.c.kind, criteria.c.text, criteria.c.checked)
        .where(criteria.c.task_uuid == tasks.c.uuid, criteria.c.kind == "ac")
        .order_by(criteria.c.n)
        .correlate(tasks)
        .subquery()
    )
    checked = case((rows.c.checked, func.json("true")), else_=func.json("false"))
    item = _keyed(shape, {"kind": rows.c.kind, "text": rows.c.text, "checked": checked}.__getitem__)
    return select(func.json_group_array(item)).scalar_subquery()


def _pull_files(pull: ColumnElement[Any]) -> ColumnElement[Any]:
    """The paths the pull store's record says `pull`, one pull request a row holds, changes; the row does not hold them."""
    record = select(_at(pull_requests.c.detail, "$.files")).where(
        pull_requests.c.repo == _at(pull, "$.repo", text=True),
        pull_requests.c.number == _at(pull, "$.number", text=True),
    )
    return func.json(record.correlate_except(pull_requests).scalar_subquery())


def _card_prs(shape: Shape) -> ColumnElement[Any]:
    pull = (
        func.json_each(func.coalesce(type_coerce(tasks.c.prs, String), "[]")).table_valued("key", "value").alias("pull")
    )
    item = _keyed(
        shape, lambda name: _pull_files(pull.c.value) if name == "files" else _at(pull.c.value, f"$.{name}")
    )
    return func.json(select(func.json_group_array(item).aggregate_order_by(pull.c.key)).scalar_subquery())


def _card_frozen(shape: Shape) -> ColumnElement[Any]:
    frozen = _at(tasks.c.meta, "$.frozen")
    held = and_(func.json_type(type_coerce(tasks.c.meta, String), "$.frozen") == "object", frozen != "{}")
    return case((held, _keyed(shape, lambda name: _at(frozen, f"$.{name}"))), else_=None)


def _card_ref(key: ColumnElement[Any], shape: Shape) -> ColumnElement[Any]:
    """The item `key` names as a `Ref`: its UUID the task's meta stamped, else its key."""
    uuid = type_coerce(tasks.c.meta, String).op("->>")(func.printf('$.uuids."%s"', key))
    return _keyed(shape, {"id": func.coalesce(func.nullif(uuid, ""), key), "key": key}.__getitem__)


def _card_milestone(shape: Shape) -> ColumnElement[Any]:
    return case((func.coalesce(tasks.c.milestone, "") == "", None), else_=_card_ref(tasks.c.milestone, shape))


def _card_dependencies(shape: Shape) -> ColumnElement[Any]:
    entry = (
        func.json_each(func.coalesce(type_coerce(tasks.c.dependencies, String), "[]"))
        .table_valued("key", "value")
        .alias("dependency")
    )
    text = type_coerce(entry.c.value, String)
    mark = func.instr(text + literal("#"), "#")
    after = func.substr(text, mark + 1)
    criterion = case((and_(after != "", after.op("NOT GLOB")(literal("*[^0-9]*"))), cast(after, Integer)), else_=None)
    fixed = {"kind": literal("TASK"), "criterion": criterion, "question": null()}

    def part(name: str, sub: Shape | None) -> ColumnElement[Any]:
        return _card_ref(func.trim(func.substr(text, 1, mark - 1)), sub or ()) if name == "task" else fixed[name]

    item = func.json_object(*(piece for key, name, sub in shape for piece in (literal(key), part(name, sub))))
    return func.json(select(func.json_group_array(item).aggregate_order_by(entry.c.key)).scalar_subquery())


#: The SQL of each scalar card field as JSON, given the done lane, read as `summary_agent`, `read_model_detail` and the
#: `Task` resolvers draw it.
_PLAIN: dict[str, Callable[[str], ColumnElement[Any]]] = {
    "id": lambda _: tasks.c.id,
    "uuid": lambda _: tasks.c.uuid,
    "key": lambda _: tasks.c.id,
    "title": lambda _: tasks.c.title,
    "state": lambda _: _lane(tasks.c.state),
    "impact": lambda _: _meta_text("impact"),
    "urgency": lambda _: _meta_text("urgency"),
    "source": lambda _: _meta_text("source"),
    "tier": lambda _: func.coalesce(func.nullif(_at(tasks.c.meta, "$.tier", text=True), ""), DEFAULT_TIER),
    "assignee": lambda _: tasks.c.assignee,
    "labels": lambda _: func.json(type_coerce(tasks.c.labels, String)),
    "type": lambda _: tasks.c.type,
    "kind": lambda _: tasks.c.kind,
    "size": lambda _: tasks.c.size,
    "workable": lambda done: func.json(case((unblocked(done), "true"), else_="false")),
    "created": lambda _: _json_value(tasks.c.created_at),
    "entered": lambda _: _json_value(tasks.c.entered_at),
    "description": lambda _: func.coalesce(tasks.c.description, ""),
    "previousLane": lambda _: case((func.coalesce(tasks.c.previous, "") == "", None), else_=_lane(tasks.c.previous)),
    "phase": lambda _: tasks.c.phase,
    "substate": lambda _: tasks.c.substate,
    "aliases": lambda _: func.json(type_coerce(tasks.c.aliases, String)),
    "startCriteria": lambda _: func.json(type_coerce(tasks.c.start_criteria, String)),
    "ask": lambda _: func.json(func.nullif(type_coerce(tasks.c.ask, String), "{}")),
    "released": lambda _: func.json(type_coerce(tasks.c.released, String)),
    "follows": lambda _: _meta_text("follows"),
    "resumeHeld": lambda _: func.json(case((_at(tasks.c.actor_memory, "$.resume_held", text=True), "true"), else_="false")),
    "updatedAt": lambda _: _json_value(tasks.c.updated_at),
}
#: The SQL of each object card field as JSON, from the selection of it.
_OBJECTS: dict[str, Callable[[Shape], ColumnElement[Any]]] = {
    "criteria": _card_criteria,
    "prs": _card_prs,
    "frozen": _card_frozen,
    "milestone": _card_milestone,
    "dependencies": _card_dependencies,
}
#: Every card field `cards` writes; an object one takes a selection of fields its stored JSON holds.
CARD_JSON = frozenset({*_PLAIN, *_OBJECTS})


@lru_cache(maxsize=32)  # a statement per selection, as `listed`; a client picks the selection, so the memo is bounded
def cards(done: str, shape: Shape, parts: bool = False, attention: str = "") -> Select[Any]:
    """The live Tasks (`live`, changed since the bound `since`), in id order, each as its card's JSON text `card`, an
    object of `shape`'s fields (`CARD_JSON`) under their response keys; with `parts`, beside the parts of its row the
    fields SQL leaves to the feed are drawn from: `id`, `lane`, `assignee`, `labels` as JSON text, the meta's `profile`
    and `awaited`, `resume_held`, `slot_wanted`, `skill`, `substate`, and the description of a Task in the `attention`
    lane as `waiting`."""
    values = [_OBJECTS[name](sub or ()) if name in _OBJECTS else _PLAIN[name](done) for _, name, sub in shape]
    card = func.json_object(
        *(part for (key, _, _), value in zip(shape, values, strict=True) for part in (literal(key), value))
    )
    columns = [card.label("card")]
    if parts:
        columns += [
            tasks.c.id,
            _lane(tasks.c.state).label("lane"),
            case((_lane(tasks.c.state) == attention, tasks.c.description)).label("waiting"),
            tasks.c.assignee,
            type_coerce(tasks.c.labels, String).label("labels"),  # JSON text: decoded only for a card with no profile
            _at(tasks.c.meta, "$.profile", text=True).label("profile"),
            _at(tasks.c.actor_memory, "$.awaited").label("awaited"),
            _at(tasks.c.actor_memory, "$.resume_held").label("resume_held"),
            _at(tasks.c.actor_memory, "$.slot_wanted").label("slot_wanted"),
            tasks.c.skill,
            tasks.c.substate,
        ]
    return select(*columns).where(live(done, bindparam("since", type_=Float))).order_by(tasks.c.id)


def _json_value(cell: ColumnElement[Any]) -> ColumnElement[Any]:
    """`cell` as a JSON value: SQLite renders a REAL to 15 digits, so a float is printed to the 17 that round-trip it."""
    if isinstance(cell.type, JSON):
        return func.json(cell)
    if isinstance(cell.type, Boolean):
        return func.json(case((cell, "true"), else_="false"))
    if isinstance(cell.type, Float):
        return func.json(case((cell.is_(None), "null"), else_=func.printf("%!.17g", cell)))
    return cell


def since(seq: int, limit: int) -> Select[Any]:
    """The Tasks changed after stream position `seq`, archived ones included, with their meta, oldest change first."""
    return select(*SUMMARY, tasks.c.meta).where(tasks.c.seq > seq).order_by(tasks.c.seq).limit(limit)


def archived(
    before: float | None,
    limit: int | None,
    milestone: str | None = None,
    ids: Collection[str] | None = None,
    since: float | None = None,
) -> Select[Any]:
    """The archived Tasks changed before `before` (None: any time), with their meta, newest first: one range of the
    archive index; `milestone` keeps those of that milestone, `ids` those it names and `since` those changed at or after it.
    A page (`limit`) orders by the index alone, so it reads that many rows and sorts none; a read of every one breaks a tie by id."""
    query = select(*SUMMARY, tasks.c.meta).where(tasks.c.archived == true())
    query = query.order_by(tasks.c.updated_at.desc()) if limit is not None else query.order_by(tasks.c.updated_at.desc(), tasks.c.id)
    if milestone is not None:
        query = query.where(tasks.c.milestone == milestone)
    if ids is not None:
        query = query.where(tasks.c.id.in_(ids))
    if since is not None:
        query = query.where(tasks.c.updated_at >= since)
    return (query if before is None else query.where(tasks.c.updated_at < before)).limit(limit)


def archived_count(milestone: str | None = None) -> Select[Any]:
    """How many Tasks are archived, of `milestone` when given: one range of the archive index."""
    query = select(func.count()).where(tasks.c.archived == true())
    return query if milestone is None else query.where(tasks.c.milestone == milestone)


def archived_ids() -> Select[Any]:
    """The ids of every archived Task: one range of the archive index."""
    return select(tasks.c.id).where(tasks.c.archived == true())


def archived_since(since: float) -> Select[Any]:
    """How many Tasks were archived at or after `since`: one range of the archive-time index."""
    return select(func.count()).where(tasks.c.archived == true(), tasks.c.archived_at >= since)


def settled_done(done: str, since: float, only: str | None = None) -> Select[Any]:
    """The Done Tasks archived at or after `since`, unordered, with the columns a `settled` entry draws (`profile`: the
    meta's): one range of the archive-time index, which an `ORDER BY id` would trade for a walk of every id; `only`
    limits them to one."""
    entry = (tasks.c.id, tasks.c.state, tasks.c.updated_at, tasks.c.title, tasks.c.milestone, tasks.c.labels)
    return _settled(done, since, only, *entry, tasks.c.kind, tasks.c.size, _meta_text("profile").label("profile"))


def settled_ids(done: str, since: float) -> Select[Any]:
    """The ids of the Done Tasks `settled_done` reads, without their summaries."""
    return _settled(done, since, None, tasks.c.id)


def _settled(done: str, since: float, only: str | None, *columns: Any) -> Select[Any]:
    lane = func.lower(func.replace(tasks.c.state, " ", "_"))
    query = select(*columns).where(tasks.c.archived == true(), tasks.c.archived_at >= since, lane.in_(done_lanes(done)))
    return query if only is None else query.where(tasks.c.id == only)


def titled(ids: Collection[str] | None = None) -> Select[Any]:
    """Each Task's id, title, milestone, labels, kind, size and meta, archived ones included, without the bodies a card
    draws; `ids` limits them to those Tasks, each one a primary-key seek."""
    query = select(tasks.c.id, tasks.c.title, tasks.c.milestone, tasks.c.labels, tasks.c.kind, tasks.c.size, tasks.c.aliases, tasks.c.members, tasks.c.meta)
    return query if ids is None else query.where(tasks.c.id.in_(ids))


_LABEL = "(SELECT substr(j.value, 6) FROM json_each(t.labels) AS j WHERE j.value LIKE '{}-%' LIMIT 1)"
_IN_CELL = (
    f"SELECT t.id FROM json_each(:ids) AS a CROSS JOIN {tasks.name} AS t ON t.id = a.value"  # one parameter, however many tasks
    " WHERE (t.kind = :kind OR (t.kind IS NULL AND t.labels LIKE :kind_label))"
    " AND (t.size = :size OR (t.size IS NULL AND t.labels LIKE :size_label))"
    " AND t.labels NOT LIKE '%\"batch-umbrella\"%'"
    " AND ((t.labels NOT LIKE '%\"kind-%\"kind-%' AND t.labels NOT LIKE '%\"size-%\"size-%')"
    f" OR (COALESCE(t.kind, {_LABEL.format('kind')}) = :kind"
    f" AND COALESCE(CAST(t.size AS TEXT), {_LABEL.format('size')}) = CAST(:size AS TEXT)))"
)


def in_cell(kind: str, size: int, among: Collection[str]) -> tuple[str, dict[str, Any]]:
    """The driver SQL and parameters for the id of each Task of `among` in the (kind, size) cell, a batch umbrella in none: a Task's
    `kind` and `size` fields, else its `kind-` and `size-` labels (`flow_metrics.model.cells.cell_of`, the first such
    label). A plain `LIKE` over the labels prunes the Tasks; one with a single label of each prefix is then in the cell
    by that match, and only one with two (or more) is tested with `json_each`. It goes to the driver as it is: the
    answer is read on every task modal, where compiling a statement costs more than running it. Only the Tasks `among`
    are looked at, each by its primary key: a cell holds every Task ever filed in it, archived ones too."""
    params = {"ids": json.dumps(list(among)), "kind": kind, "size": size, "kind_label": f'%"kind-{kind}"%', "size_label": f'%"size-{size}"%'}
    return _IN_CELL, params


def dependencies_of(ids: Collection[str]) -> Select[Any]:
    """The id and dependencies of each Task `ids` names, archived ones included, each one a primary-key seek."""
    return select(tasks.c.id, tasks.c.dependencies).where(tasks.c.id.in_(ids))


#: The stream position of the newest change: one seek on the `seq` index.
POSITION = select(func.max(tasks.c.seq))
