"""The statements that read the Task tables: each is one index seek or one bounded index range, never a table scan.

`ReadModel` runs them; the tests EXPLAIN them. Archived Tasks stay out of every live query by the `archived_at IS NULL`
predicate the partial indexes carry, so the cost of a read follows the live board, not the whole History.
"""

import json
from collections.abc import Collection
from typing import Any

from sqlalchemy import (
    JSON,
    BindParameter,
    ColumnElement,
    Select,
    and_,
    bindparam,
    exists,
    func,
    literal_column,
    or_,
    select,
    true,
    type_coerce,
)

from starpulse.event_log.readmodel.tables import criteria, dependencies, tasks
from starpulse.event_log.store.board_tables import TASK_MACHINE, machine_states, machines
from starpulse.event_log.tables import milestones, task_links

#: The Task model's `id` and `uuid` as a row read by name holds them: the table stores them as `key` and `id`.
ID, UUID = tasks.c.id.label("id"), tasks.c.uuid.label("uuid")


def dependency_keys(task: str) -> str:
    """The SQL of the JSON array of the keys of the Tasks the Task stored under the id `task` waits on, in the order it
    lists them: its `task_dependencies` rows, read with its own."""
    return (
        f'(SELECT json_group_array(target."key" ORDER BY d."n") FROM "{dependencies.name}" AS d '
        f'JOIN "{tasks.name}" AS target ON target."id" = d."depends_on_task_id" WHERE d."task_id" = {task})'
    )


#: A Task's dependencies as a list of keys, read in the statement that reads the Task.
DEPENDENCIES = type_coerce(literal_column(dependency_keys(f'"{tasks.name}"."id"')), JSON).label("dependencies")
#: The key of the milestone a Task names, as the Task model holds it: empty when it names none.
MILESTONE = func.coalesce(
    select(milestones.c.key).where(milestones.c.id == tasks.c.milestone_id).scalar_subquery(), ""
).label("milestone")


def _key_of(state_id: ColumnElement[str], name: str) -> ColumnElement[str]:
    return select(machine_states.c.key).where(machine_states.c.id == state_id).scalar_subquery().label(name)


def state_named(key: str) -> ColumnElement[str]:
    """The id of the Board machine's state `key` names, null when it names none."""
    return (
        select(machine_states.c.id)
        .join(machines, machines.c.id == machine_states.c.machine_id)
        .where(machines.c.name == TASK_MACHINE, machine_states.c.key == key)
        .scalar_subquery()
    )


def _in_done(done: str, table: Any = tasks) -> ColumnElement[bool]:
    return table.c.state_id == state_named(done)


#: The key of the state a Task's `state_id` names and of its `previous_id`, null for none.
STATE_KEY, PREVIOUS_KEY = _key_of(tasks.c.state_id, "state_key"), _key_of(tasks.c.previous_id, "previous_key")
#: The lane a Task shows as the label of its `state_id` and `previous_id`, empty for none, as the Task model holds them,
#: and the phase, substate and skill flow its `phase_id`, `substate_id` and `skill_id` name, null for none.
STATE = func.coalesce(
    select(machine_states.c.label).where(machine_states.c.id == tasks.c.state_id).scalar_subquery(), ""
).label("state")
PREVIOUS = func.coalesce(
    select(machine_states.c.label).where(machine_states.c.id == tasks.c.previous_id).scalar_subquery(), ""
).label("previous")
PHASE, SUBSTATE = _key_of(tasks.c.phase_id, "phase"), _key_of(tasks.c.substate_id, "substate")
SKILL = select(machines.c.name).where(machines.c.id == tasks.c.skill_id).scalar_subquery().label("skill")


def _holds(role: str) -> ColumnElement[bool]:
    return exists(
        select(machine_states.c.id).where(machine_states.c.id == tasks.c.state_id, machine_states.c.role == role)
    )


_BOARD_DRAWS_FINAL = exists(
    select(machine_states.c.id)
    .join(machines, machines.c.id == machine_states.c.machine_id)
    .where(machines.c.name == TASK_MACHINE, machine_states.c.role == "final")
)
#: Whether the Task is archived, as `fold` derives it: it holds a final state, or, on a Board that declares none, it has an
#: archive time and is not Done.
ARCHIVED = or_(_holds("final"), and_(tasks.c.archived_at.is_not(None), ~_holds("done"), ~_BOARD_DRAWS_FINAL)).label(
    "archived"
)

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
    tasks.c.assignee,
    PREVIOUS,
    tasks.c.released,
    ARCHIVED,
    tasks.c.archived_at,
    tasks.c.labels,
    tasks.c.kind,
    tasks.c.size,
    tasks.c.mode,
    tasks.c.start_criteria,
    tasks.c.ask,
    tasks.c.created_at,
    tasks.c.entered_at,
    tasks.c.updated_at,
    UUID,
    tasks.c.aliases,
    tasks.c.actor_memory,
    tasks.c.dependency_kinds,
    tasks.c.model,
    tasks.c.effort,
    tasks.c.impact,
    tasks.c.urgency,
    tasks.c.tier,
    tasks.c.source,
    tasks.c.follows,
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


def live(done: str, since: float | BindParameter[Any]) -> ColumnElement[bool]:
    """The live Tasks: unarchived, and either outside the done lanes or changed at or after `since`.

    The partial index `ix_tasks_live_set` on `(state_id, updated_at)` serves it, so a Done Task
    changed before `since` costs the read nothing.
    """
    return and_(
        tasks.c.archived_at.is_(None), or_(tasks.c.state_id.is_not(state_named(done)), tasks.c.updated_at >= since)
    )


def held_tasks() -> Select[Any, Any, str]:
    """The key and State of each unarchived Task, Done ones of any age included."""
    return select(tasks.c.id.label("task"), STATE, STATE_KEY).where(tasks.c.archived_at.is_(None))


def live_uuids(done: str, since: float) -> Select[Any]:
    """The UUIDs of the live Tasks (`live`)."""
    return select(tasks.c.uuid).where(live(done, since))


def held_done(done: str) -> Select[Any]:
    """The ids of unarchived Done Tasks of any age, in id order."""
    return select(tasks.c.id).where(tasks.c.archived_at.is_(None), _in_done(done)).order_by(tasks.c.id)


def done_with_source(source: str, done: str) -> Select[Any]:
    """The ids of the Tasks in a done lane, archived or not, filed under `source`, in id order."""
    return select(tasks.c.id).where(tasks.c.source == source, _in_done(done)).order_by(tasks.c.id)


#: The task, role and reference of each link of `roles` the tasks of `uuids` hold, oldest first: one seek of the links'
#: unique natural-key index per task. Built once, so a read pays neither building the statement nor its cache key.
LINKED = (
    select(task_links.c.task_id, task_links.c.role, task_links.c.ref)
    .where(
        task_links.c.task_id.in_(bindparam("uuids", expanding=True)),
        task_links.c.role.in_(bindparam("roles", expanding=True)),
    )
    .order_by(task_links.c.at, task_links.c.ref)
)


def cited() -> Select[Any]:
    """The unarchived Tasks with a `delivers` or `cites` link to any change, in id order."""
    return (
        select(tasks.c.id)
        .distinct()
        .join(task_links, task_links.c.task_id == tasks.c.uuid)
        .where(tasks.c.archived_at.is_(None), task_links.c.role.in_(("delivers", "cites")))
        .order_by(tasks.c.id)
    )


def citing(ref: str, any_case: bool = False) -> Select[Any]:
    """The unarchived Tasks with a `delivers` or `cites` link to the change `ref`, in id order: a seek of the links' reference.

    `any_case` matches a `ref` someone typed, in either case, by reading every link instead.
    """
    return cited().where(func.lower(task_links.c.ref) == ref.lower() if any_case else task_links.c.ref == ref)


def citers(refs: Collection[str], done: str | None = None) -> Select[Any]:
    """The Tasks, archived or not, with a `cites` link to any of `refs`, matched exactly, in id order, less those in the
    `done` lane when given: a seek of the links' reference per ref."""
    linked = select(task_links.c.task_id).where(task_links.c.ref.in_(refs), task_links.c.role == "cites")
    found = select(tasks.c.id).where(tasks.c.uuid.in_(linked)).order_by(tasks.c.id)
    return found if done is None else found.where(tasks.c.state_id.is_not(state_named(done)))


def _cold(done: str, since: float) -> ColumnElement[bool]:
    return and_(
        tasks.c.archived_at.is_(None),
        _in_done(done),
        tasks.c.updated_at < since,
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


def live_values(done: str, since: float, column: str) -> Select[Any, Any]:
    """The live Tasks' ids, each with its `column` and nothing else, in id order."""
    value = DEPENDENCIES if column == "dependencies" else tasks.c[column]
    return select(tasks.c.id, value).where(live(done, since)).order_by(tasks.c.id)


def dependents_of(done: str, since: float, ids: Collection[str]) -> Select[Any]:
    """The live Tasks that list a Task `ids` name, an id of any case, as a dependency, in id order."""
    target = tasks.alias("target")
    return (
        select(tasks.c.id)
        .join(dependencies, dependencies.c.task_id == tasks.c.uuid)
        .join(target, target.c.uuid == dependencies.c.depends_on_task_id)
        .where(live(done, since), func.lower(target.c.id).in_([name.lower() for name in ids]))
        .distinct()
        .order_by(tasks.c.id)
    )


def live_criteria(done: str, since: float, only: str | None = None) -> Select[Any]:
    """The live Tasks' Acceptance Criteria, in task and number order; `only` limits them to one Task's."""
    query = (
        select(tasks.c.id.label("task_id"), criteria.c.kind, criteria.c.text, criteria.c.checked)
        .join(tasks, tasks.c.uuid == criteria.c.task_id)
        .where(live(done, since), criteria.c.kind == "ac")
        .order_by(tasks.c.id, criteria.c.n)
    )
    return query if only is None else query.where(tasks.c.id == only)


def unblocked(done: str) -> ColumnElement[bool]:
    """Whether the Task has no dependency outside the done state of `done`: each one is a Task some row holds, so one that
    is neither archived nor done blocks it."""
    target = tasks.alias("target")
    blocked = (
        select(1)
        .select_from(dependencies.join(target, target.c.uuid == dependencies.c.depends_on_task_id))
        .where(
            dependencies.c.task_id == tasks.c.uuid,
            target.c.archived_at.is_(None),
            target.c.state_id.is_not(state_named(done)),
        )
    )
    return ~exists(blocked.correlate(tasks))


def since(seq: int, limit: int) -> Select[Any]:
    """The Tasks changed after stream position `seq`, archived ones included, oldest change first."""
    return select(*SUMMARY).where(tasks.c.seq > seq).order_by(tasks.c.seq).limit(limit)


def archived_count(milestone: str | None = None, label: str | None = None) -> Select[Any]:
    """How many Tasks are archived, of `milestone` and carrying `label` when given: one range of the archive index, which
    holds the labels, so a `label` alone reads no row of the table."""
    query = select(func.count()).where(tasks.c.archived_at.is_not(None))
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
    query = select(tasks.c.id).where(tasks.c.archived_at.is_not(None))
    return query if since is None else query.where(tasks.c.archived_at >= since)


def archived_since(since: float) -> Select[Any]:
    """How many Tasks were archived at or after `since`: one range of the archive-time index."""
    return select(func.count()).where(tasks.c.archived_at >= since)


def settled_done(done: str, since: float, only: str | None = None) -> Select[Any]:
    """The Done Tasks archived at or after `since`, unordered, with the columns a `settled` entry draws: one range of the
    archive-time index, which an `ORDER BY id` would trade for a walk of every id; `only` limits them to one."""
    entry = (ID, _key_of(tasks.c.state_id, "state"), tasks.c.updated_at, tasks.c.title, MILESTONE, tasks.c.labels)
    return _settled(done, since, only, *entry, tasks.c.kind, tasks.c.size, tasks.c.model, tasks.c.effort)


def settled_ids(done: str, since: float) -> Select[Any]:
    """The ids of the Done Tasks `settled_done` reads, without their summaries."""
    return _settled(done, since, None, tasks.c.id)


def _settled(done: str, since: float, only: str | None, *columns: Any) -> Select[Any]:
    query = select(*columns).where(tasks.c.archived_at >= since, _in_done(done))
    return query if only is None else query.where(tasks.c.id == only)


def spend_splits(task_id: str) -> Select[Any, Any, Any]:
    """The `umbrella`, `member` and `task` of each split-out member `task_id` is the umbrella or the new task of: one
    walk of the partial index of members records, whose literal predicate the query repeats to use it."""
    held = func.json_each(tasks.c.members).table_valued("key", "value").alias("held")
    member = func.json_extract(held.c.value, "$.split")
    return (
        select(tasks.c.id.label("umbrella"), member.label("member"), held.c.key.label("task"))
        .select_from(tasks.join(held, true()))
        .where(
            tasks.c.members != literal_column("'{}'"),
            member.is_not(None),
            or_(tasks.c.id == task_id, held.c.key == task_id),
        )
        .order_by(tasks.c.id, held.c.key)
    )


def titled(ids: Collection[str] | None = None) -> Select[Any]:
    """Each Task's id, title, milestone, labels, kind, size, model and effort, archived ones included, without the bodies a card
    draws; `ids` limits them to those Tasks, each one a primary-key seek."""
    query = select(
        ID,
        tasks.c.title,
        MILESTONE,
        tasks.c.labels,
        tasks.c.kind,
        tasks.c.size,
        tasks.c.aliases,
        tasks.c.members,
        tasks.c.model,
        tasks.c.effort,
    )
    return query if ids is None else query.where(tasks.c.id.in_(ids))


_IN_CELL = (
    f"SELECT json_group_array(t.key) FROM json_each(:ids) AS a CROSS JOIN {tasks.name} AS t ON t.key = a.value"  # one parameter, however many tasks
    " WHERE t.kind = :kind AND t.size = :size AND t.labels NOT LIKE '%\"batch-umbrella\"%'"
)


def in_cell(kind: str, size: int, among: Collection[str]) -> tuple[str, dict[str, Any]]:
    """The driver SQL and parameters for one JSON array of the id of each Task of `among` in the (kind, size) cell, a batch
    umbrella in none: a Task's `kind` and `size` fields (`metrics.model.cells.cell_of`). It goes to the driver as it
    is: the answer is read on every task modal, where compiling a statement costs more than running it. Only the Tasks
    `among` are looked at, each by its primary key: a cell holds every Task ever filed in it, archived ones too."""
    return _IN_CELL, {"ids": json.dumps(list(among)), "kind": kind, "size": size}


def dependencies_of(ids: Collection[str]) -> Select[Any]:
    """The id and dependencies of each Task `ids` names, archived ones included, each one a primary-key seek."""
    return select(ID, DEPENDENCIES).where(tasks.c.id.in_(ids))
