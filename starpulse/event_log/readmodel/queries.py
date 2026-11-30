"""The statements that read the Task tables: each is one index seek or one bounded index range, never a table scan.

`ReadModel` runs them; the tests EXPLAIN them. Archived Tasks stay out of every live query by the `archived = 0`
predicate the partial indexes carry, so the cost of a read follows the live board, not the whole History.
"""

from collections.abc import Collection
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    bindparam,
    column,
    exists,
    false,
    func,
    literal_column,
    or_,
    select,
    true,
)

from starpulse.event_log.readmodel.tables import criteria, tasks
from starpulse.event_log.tables import task_links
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
    tasks.c.updated_at,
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
    tasks.c.open_dependencies,
)


def live(done: str, since: float) -> ColumnElement[bool]:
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
    .where(task_links.c.task.in_(bindparam("uuids", expanding=True)), task_links.c.role.in_(bindparam("roles", expanding=True)))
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


def with_field(field_column: str, value: object) -> Select[Any]:
    """The ids of unarchived Tasks whose declared, queried field's generated column equals `value`."""
    return select(tasks.c.id).where(tasks.c.archived == false(), column(field_column) == value).order_by(tasks.c.id)


def ready(state: str, done: str, only: str | None = None) -> Select[Any]:
    """The ids of unarchived Tasks in `state` none of whose dependencies is outside `done_lanes(done)`; with `only`,
    just that Task's id when it is one.

    `state` is a stored status (`Ready`) and `done` a lane id (`done`), as `lane_id` makes one; a dependency with no
    row blocks too: it is a Task the board has not imported yet.
    """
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
    ready_tasks = select(tasks.c.id).where(
        tasks.c.archived == false(), tasks.c.state == state, ~exists(blocked.correlate(tasks))
    )
    return (ready_tasks if only is None else ready_tasks.where(tasks.c.id == only)).order_by(tasks.c.id)


def since(seq: int, limit: int) -> Select[Any]:
    """The Tasks changed after stream position `seq`, archived ones included, with their meta, oldest change first."""
    return select(*SUMMARY, tasks.c.meta).where(tasks.c.seq > seq).order_by(tasks.c.seq).limit(limit)


def archived(before: float | None, limit: int, milestone: str | None = None) -> Select[Any]:
    """The archived Tasks changed before `before` (None: any time), with their meta, newest first: one range of the
    archive index; `milestone` keeps those of that milestone."""
    query = select(*SUMMARY, tasks.c.meta).where(tasks.c.archived == true()).order_by(tasks.c.updated_at.desc(), tasks.c.id)
    if milestone is not None:
        query = query.where(tasks.c.milestone == milestone)
    return (query if before is None else query.where(tasks.c.updated_at < before)).limit(limit)


def archived_ids() -> Select[Any]:
    """The ids of every archived Task: one range of the archive index."""
    return select(tasks.c.id).where(tasks.c.archived == true())


def archived_since(since: float) -> Select[Any]:
    """How many Tasks were archived at or after `since`: one range of the archive-time index."""
    return select(func.count()).where(tasks.c.archived == true(), tasks.c.archived_at >= since)


def settled_done(done: str, since: float, only: str | None = None) -> Select[Any]:
    """The Done Tasks archived at or after `since`, with their meta, unordered: one range of the archive-time index,
    which an `ORDER BY id` would trade for a walk of every id; `only` limits them to one."""
    lane = func.lower(func.replace(tasks.c.state, " ", "_"))
    query = select(*SUMMARY, tasks.c.meta).where(
        tasks.c.archived == true(), tasks.c.archived_at >= since, lane.in_(done_lanes(done))
    )
    return query if only is None else query.where(tasks.c.id == only)


def titled(ids: Collection[str] | None = None) -> Select[Any]:
    """Each Task's id, title, milestone, labels, kind, size and meta, archived ones included, without the bodies a card
    draws; `ids` limits them to those Tasks, each one a primary-key seek."""
    query = select(tasks.c.id, tasks.c.title, tasks.c.milestone, tasks.c.labels, tasks.c.kind, tasks.c.size, tasks.c.meta)
    return query if ids is None else query.where(tasks.c.id.in_(ids))


def dependencies_of(ids: Collection[str]) -> Select[Any]:
    """The id and dependencies of each Task `ids` names, archived ones included, each one a primary-key seek."""
    return select(tasks.c.id, tasks.c.dependencies).where(tasks.c.id.in_(ids))


#: The stream position of the newest change: one seek on the `seq` index.
POSITION = select(func.max(tasks.c.seq))
