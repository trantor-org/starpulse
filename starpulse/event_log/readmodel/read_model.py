"""The read model's reads: what the page, the agent CLI, search and the Scheduler ask of the Task tables."""

import json
import sqlite3
import zlib
from collections.abc import Collection, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from functools import cache
from typing import Any, cast

from pydantic_core import from_json, to_json
from sqlalchemy import (
    CompoundSelect,
    Connection,
    Engine,
    Select,
    and_,
    bindparam,
    func,
    literal_column,
    or_,
    select,
    true,
    union_all,
)

from starpulse.contracts.stamps import iso
from starpulse.event_log import fixed_sql, latest, machine_refs
from starpulse.event_log.pinned import connected, pin
from starpulse.event_log.readmodel import card_fields, hot_sql, queries, rows, task_uuid
from starpulse.event_log.readmodel.fold import Row
from starpulse.event_log.readmodel.machine_fold import agent_of
from starpulse.event_log.readmodel.tables import machine_tasks, tasks
from starpulse.event_log.tables import RUN_TRAIL_MACHINES, epoch, epoch_sql, from_stored, machine_events, stored

#: One primary-key seek on a modal's open, where the whole row's several statements compile and run for nothing it draws.
_STUB = (
    f"SELECT key AS id, id AS uuid, coalesce((SELECT s.label FROM machine_states AS s WHERE s.id = tasks.state_id), '') AS state, {epoch_sql('updated_on')} AS updated_on, {epoch_sql('archived_on')} AS archived_on, "
    f"{rows.ARCHIVED_SQL} AS archived, "
    "(SELECT s.key FROM machine_states AS s WHERE s.id = tasks.state_id) AS state_key FROM tasks WHERE key = ? OR id = ?"
)


#: Each alias a Task lists beside the Task, in the rows `ix_tasks_aliased` holds.
_ALIASES = func.json_each(tasks.c.aliases).table_valued("value")
_ALIASED = tasks.c.aliases != literal_column("'[]'")

_mt = machine_tasks.c
_UUID_LENGTH = 36
#: What a machine row's subject is called: its task, by the key the task answers to now, or its run's name.
_SUBJECT = func.coalesce(task_uuid.key_of(_mt.task_id), _mt.run)
#: A machine row's columns as read: its machine and its subject first, which order the rows.
_MACHINE_COLUMNS = (
    machine_refs.name_of(_mt.machine_id).label("machine"),
    _SUBJECT.label("task"),
    machine_refs.key_of(_mt.state_id).label("state"),
    _mt.steps,
    _mt.active_on,
    _mt.trail,
    _mt.step_data,
)


def _windowed(statement: Select, live: Select, since: Any) -> CompoundSelect:
    """`statement`'s rows of the live tasks `live` names, with those of the rest placed at or after `since`."""
    return union_all(
        statement.where(_mt.task_id.in_(live)),
        statement.where(_mt.active_on >= since, or_(_mt.task_id.is_(None), _mt.task_id.not_in(live))),
    )


#: One task's row on every machine, and the lane it holds the task in, of the task named `task`, in the live window or placed at or after
#: `since`: `ReadModel._placed` for the one task a Detail read asks, built once per done lane since building it per call cost more than running it.
@cache
def _placed_of(done: str) -> CompoundSelect:
    live = queries.live_uuids(done, bindparam("live_since", type_=queries.tasks.c.updated_on.type)).where(
        task_uuid.of(bindparam("task")) == queries.UUID
    )
    statement = select(*_MACHINE_COLUMNS).where(
        or_(_mt.task_id == task_uuid.of(bindparam("task")), _mt.run == bindparam("task"))
    )
    return _windowed(statement, live, bindparam("since", type_=_mt.active_on.type))


@cache
def _live_of(done: str) -> Select:
    """The key of the task named `task` when it is live (`queries.live`)."""
    alive = queries.live_uuids(done, bindparam("live_since", type_=queries.tasks.c.updated_on.type))
    return select(queries.ID).where(bindparam("task") == queries.ID, queries.UUID.in_(alive))


#: One task's row on a machine, built once: the history writer reads it in an append's transaction, under the write lock.
_AGENT = select(*_MACHINE_COLUMNS).where(
    _mt.machine_id == machine_refs.id_of(bindparam("machine")),
    or_(_mt.task_id == task_uuid.of(bindparam("task")), _mt.run == bindparam("task")),
)


class ReadModel:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @property
    def engine(self) -> Engine:
        """The database the read model's rows and the Events they are folded from are in."""
        return self._engine

    @property
    def _latest(self) -> latest.Latest:
        return latest.of(self._engine)

    def pinned(self) -> AbstractContextManager[None]:
        """Within the block every read of the store on this thread shares one pooled connection (`pin`)."""
        return pin(self._engine)

    def _reading(self) -> AbstractContextManager[Connection]:
        return connected(self._engine)

    def task(self, task_id: str) -> Row | None:
        """The Task's whole row, archived or not, found by its id in any case, else by its UUID or an alias; None when it has none."""
        with self._reading() as db:
            if found := rows.load(db, task_id) or rows.load_any_case(db, task_id):
                return found
            named = db.execute(select(tasks.c.id).where(tasks.c.uuid == task_id)).scalar()
            if named is None:
                named = db.execute(
                    select(tasks.c.id).where(_ALIASED, _ALIASES.c.value.in_((task_id, task_id.lower())))
                ).scalar()
            return None if named is None else rows.load(db, named)

    def tasks(self, ids: Collection[str]) -> dict[str, Row]:
        """`task` of each of `ids` a Task is stored under, spelled as stored, read together (`rows.load_many`)."""
        with self._reading() as db:
            return rows.load_many(db, ids)

    def stub(self, task_id: str) -> Mapping[str, Any] | None:
        """The id, UUID, archived flag, state and last change of the Task `task` finds, without the criteria, comments and
        links of its whole row."""
        with self._reading() as db:
            found = db.exec_driver_sql(_STUB, (task_id, task_id)).mappings().first()
        if found is None:
            return self.task(task_id)
        return dict(found) | {"uuid": found["uuid"] if rows.UUID.fullmatch(found["uuid"]) else ""}  # as `task` gives it

    def resolve(self, token: str) -> str | None:
        """The id of the Task that `token` names, as its id in any case, its UUID or an alias; None when it names none."""
        found = self.task(token)
        return None if found is None else str(found["id"])

    def snapshot(self, done: str, since: float, only: str | None = None) -> list[dict[str, Any]]:
        """The live Tasks (`queries.live`: unarchived, not done or changed since `since`) as summaries with their
        Acceptance Criteria, in id order; `only` limits them to that one Task, when it is live."""
        summaries = self._summaries(queries.snapshot(done, since, only))
        by_task: dict[str, list[dict[str, Any]]] = {summary["id"]: [] for summary in summaries}
        for item in self._summaries(queries.live_criteria(done, since, only)):
            by_task.get(item.pop("task_id"), []).append(item)
        return [summary | {"criteria": by_task[summary["id"]]} for summary in summaries]

    def live_values(self, done: str, since: float, column: str) -> list[tuple[str, Any]]:
        """The live Tasks' ids, each with its `column` and nothing else, in id order."""
        with self._reading() as db:
            return [(task, value) for task, value in db.execute(queries.live_values(done, since, column))]

    def listed(
        self,
        done: str,
        since: float,
        columns: Collection[str],
        *,
        workable: bool = False,
        criteria: bool = False,
        only: Collection[str] | None = None,
    ) -> list[dict[str, Any]]:
        """The live Tasks as `snapshot` has them, each holding only `columns` of its row (its stored `prs` among them),
        whether it is `ready` when `workable`, and its `criteria` when asked; with `only`, just those of that id set."""
        sql, bound = hot_sql.listed(columns, workable, criteria, only)
        with self._reading() as db:
            params = {**bound, "since": stored(since), **hot_sql.done_params(done)}
            return from_json(db.exec_driver_sql(sql, params).scalar_one())

    def cards(
        self,
        done: str,
        since: float,
        shape: hot_sql.Shape,
        *,
        parts: bool = False,
        attention: str = "",
        only: Collection[str] | None = None,
    ) -> list[Any]:
        """The live Tasks as `hot_sql.cards` has them: each card's JSON text of `shape`, and with `parts` the row
        parts the feed draws the rest of its fields from; with `only`, just those of that id set."""
        named = {} if only is None else {"only": to_json(list(only)).decode()}
        with self._reading() as db:
            params = {**named, "since": stored(since), "attention": attention, **hot_sql.done_params(done)}
            texts, held = db.exec_driver_sql(hot_sql.cards(shape, parts, only is not None), params).one()
        found = sorted(
            zip(from_json(held), texts.split("\x1e") if texts else [], strict=True), key=lambda row: row[0][0]
        )
        if not parts:
            return [hot_sql.CardText(card) for _, card in found]
        return [hot_sql.CardRow(card, *item) for item, card in found]

    def page(
        self,
        done: str,
        since: float,
        shape: hot_sql.Shape,
        selection: hot_sql.Selection,
        *,
        limit: int,
        after: tuple[float, str] | None = None,
        attention: str = "",
    ) -> list[hot_sql.CardRow]:
        """Up to `limit` of the Tasks `selection` keeps past `after`, in the list's order, each as `cards` has one with
        its parts."""
        sql, bound = hot_sql.page(shape, selection, after)
        with self._selecting(selection) as db:
            params = {
                **bound,
                "since": stored(since),
                "attention": attention,
                "limit": limit,
                **hot_sql.done_params(done),
            }
            texts, held = db.exec_driver_sql(sql, params).one()
        if not texts:
            return []
        found = zip(from_json(held), texts.split("\x1e"), strict=True)
        ordered = sorted(found, key=lambda row: row[0][0])
        if selection.newest_first:
            ordered.sort(key=lambda row: row[0][-1], reverse=True)  # a stable sort: a tie stays in id order
        return [hot_sql.CardRow(card, *item[:-1]) for item, card in ordered]

    def count(self, done: str, since: float, selection: hot_sql.Selection) -> int:
        """How many Tasks `selection` keeps."""
        sql, bound = hot_sql.count(selection)
        with self._selecting(selection) as db:
            return db.exec_driver_sql(sql, {**bound, "since": stored(since), **hot_sql.done_params(done)}).scalar_one()

    @contextmanager
    def _selecting(self, selection: hot_sql.Selection) -> Generator[Connection]:
        with self._reading() as db:
            if selection.q is not None and not selection.q.isascii():
                driver = cast(sqlite3.Connection, db.connection.driver_connection)
                driver.create_function("py_lower", 1, str.lower, deterministic=True)
            yield db

    def archived(
        self,
        before: float | None,
        limit: int | None,
        milestone: str | None = None,
        ids: Collection[str] | None = None,
        since: float | None = None,
        offset: int = 0,
        label: str | None = None,
        described: bool = False,
    ) -> list[dict[str, Any]]:
        """Up to `limit` (None: every one) archived Tasks changed before `before` (None: any time), newest first, of
        `milestone`, of `ids`, changed at or after `since` and carrying `label` when given; a limited read skips the
        newest `offset`. `described` adds each one's description."""
        if ids is not None and not ids:
            return []  # a board read asks this of its done Tasks, and with none done a query is only a wait for the GIL
        with self._reading() as db:
            found = db.exec_driver_sql(
                *hot_sql.archived(before, limit, milestone, ids, since, offset, label, described)
            )
            return from_json(found.scalar_one())

    def dependencies_of(self, ids: Collection[str]) -> dict[str, list[str]]:
        """The dependencies of each Task `ids` names, an id of any case (Task ids are upper case), archived Tasks included."""
        wanted = {name for task in ids for name in (task, task.upper())}
        return {
            item["id"]: list(item["dependencies"] or []) for item in self._summaries(queries.dependencies_of(wanted))
        }

    def aliased(self) -> dict[str, str]:
        """The Task id behind each alias a Task lists, archived Tasks included, from `ix_tasks_aliased`: reading them off
        the wide task rows took 4 s of the Page API's start."""
        listed = select(tasks.c.id, _ALIASES.c.value).join_from(tasks, _ALIASES, true()).where(_ALIASED)
        with self._reading() as db:
            return {alias: task for task, alias in db.execute(listed)}

    def titled(self, ids: Collection[str] | None = None) -> dict[str, dict[str, Any]]:
        """Every Task's `title`, `labels`, `kind`, `size` and `milestone` by id, archived Tasks
        included, or those of `ids` alone; an unset kind, size or milestone is None."""
        with self._reading() as db:
            found = from_json(db.execute(queries.titled(ids)).scalar_one())
        return {item.pop("id"): item for item in found}

    def created(self, ids: Collection[str]) -> dict[str, float]:
        """When each of the Tasks `ids` names was made, by id, archived Tasks included; an id that names none is absent."""
        with self._reading() as db:
            return {key: made.timestamp() for key, made in db.execute(queries.created(ids))}

    def linked(self, uuids: Collection[str], roles: Collection[str]) -> dict[str, list[tuple[str, str]]]:
        """The `(role, reference)` of each link of `roles` that each task holds, oldest first, by the task's UUID; a task with none is absent."""
        found: dict[str, list[tuple[str, str]]] = {}
        if not uuids:
            return found
        with self._reading() as db:
            for task, role, ref in db.execute(queries.LINKED, {"uuids": list(uuids), "roles": list(roles)}):
                found.setdefault(task, []).append((role, ref))
        return found

    def links(self, uuid: str) -> list[dict[str, Any]]:
        """Every link of the task with UUID `uuid`, of any role, oldest first, as stored."""
        with self._reading() as db:
            found = db.exec_driver_sql(hot_sql.LINKS, (uuid,))
            return [{"role": role, "ref": ref, "requestedBy": by, "at": at} for role, ref, by, at in found]

    def citing(self, ref: str, any_case: bool = False) -> list[str]:
        """The ids of unarchived Tasks with a `delivers` or `cites` link to the change `ref`, in id order."""
        return self._ids(queries.citing(ref, any_case))

    def citers(self, refs: Collection[str], done: str | None = None) -> list[str]:
        """The ids of Tasks with a `cites` link to any of `refs`, archived or not, less those in the `done` lane."""
        return self._ids(queries.citers(refs, done))

    def cited(self) -> list[str]:
        """The ids of unarchived Tasks with a `delivers` or `cites` link to any change, in id order."""
        return self._ids(queries.cited())

    def linking(self, ref: str) -> list[str]:
        """The ids of Tasks, archived or not, with a `delivers` or `cites` link to the change `ref`, in id order."""
        return self._ids(queries.linking(ref))

    def drawing_open_prs(self) -> list[str]:
        """The ids of Tasks, archived or not, whose row draws a pull request open, in id order."""
        return self._ids(queries.drawing_open_prs())

    def assignees(self) -> list[str]:
        """Every id a task is held under."""
        with self._reading() as db:
            return list(db.exec_driver_sql("SELECT DISTINCT assignee FROM tasks WHERE assignee <> ''").scalars())

    def stored_prs(self, ids: Collection[str]) -> dict[str, list[dict[str, Any]]]:
        """The pull requests each of `ids` holds (`store_prs`), by task id; a task with no row is left out."""
        if not ids:
            return {}
        with self._reading() as db:
            found = db.exec_driver_sql(*hot_sql.stored_prs(ids)).mappings()
            return {row["id"]: row["prs"] or [] for row in (fixed_sql.decode(tasks, row) for row in found)}

    def store_prs(self, prs: Mapping[str, list[dict[str, Any]]]) -> None:
        """Set the pull requests each task's row holds (`prs`, by task id): the card's scalar fields of each, so a list
        reads them with no pull store lookup. The pull store's saves and a task's links are what change them, so this
        is the one write a Task's row does not make."""
        with self._engine.begin() as db:
            card_fields.store_prs(db, prs)

    def held_tasks(self) -> list[tuple[str, str, str | None]]:
        """The key, State label and State key of each unarchived Task, Done ones of any age included."""
        with self._reading() as db:
            return [(row.task, row.state, row.state_key) for row in db.execute(queries.held_tasks())]

    def held_done(self, done: str) -> list[str]:
        """The ids of unarchived Done Tasks of any age, in id order."""
        return self._ids(queries.held_done(done))

    def finished(self, ids: Collection[str], done: str) -> set[str]:
        """The ids among `ids` of Tasks a dependency no longer waits on: archived, or Done of any age."""
        with self._reading() as db:
            return set(db.exec_driver_sql(*hot_sql.finished(ids, done)).scalars())

    def done_with_source(self, source: str, done: str) -> list[str]:
        """The ids of the Tasks in a done lane, archived or not, filed under `source`, in id order."""
        return self._ids(queries.done_with_source(source, done))

    def closed_referrers(
        self, source_prefix: str, refs: Collection[str], done: str
    ) -> list[tuple[list[str], list[str]]]:
        """The labels and references of each closed Task filed under `source_prefix` that references one of `refs`."""
        with self._reading() as db:
            rows = db.execute(queries.closed_referrers(source_prefix, refs, done))
            return [(labels, references) for labels, references in rows]

    def milestone_done(self, done: str, since: float) -> dict[str, int]:
        """How many Done Tasks last changed before `since` each milestone holds, the ones `snapshot` leaves out."""
        with self._reading() as db:
            return {milestone: count for milestone, count in db.execute(queries.milestone_done(done, since))}

    def cold_done(self, done: str, since: float, only: str | None = None) -> dict[str, str]:
        """The milestone of each Done Task `milestone_done` counts, by id; `only` limits them to one Task."""
        with self._reading() as db:
            return {task: milestone for task, milestone in db.execute(queries.cold_done(done, since, only))}

    def archived_ids(self, since: float | None = None) -> set[str]:
        """The ids of every archived Task, or of those archived at or after `since`."""
        return set(self._ids(queries.archived_ids(since)))

    def archived_count(self, milestone: str | None = None, label: str | None = None) -> int:
        """How many Tasks are archived, of `milestone` and carrying `label` when given."""
        with self._reading() as db:
            return db.execute(queries.archived_count(milestone, label)).scalar_one()

    def archived_since(self, since: float) -> int:
        """How many Tasks were archived at or after `since`."""
        with self._reading() as db:
            return db.execute(queries.archived_since(since)).scalar_one()

    def settled_done(self, done: str, since: float, only: str | None = None) -> list[dict[str, Any]]:
        """The archived Done Tasks archived at or after `since`, in id order; `only` limits them to one."""
        found = queries.settled_done(done, since, only).subquery()
        values = {column.name: column for column in found.c} | {
            "labels": func.json(found.c.labels),
            "updated_on": func.json(func.printf("%!.17g", epoch(found.c.updated_on))),
        }
        entry = func.json_object(*(part for named in values.items() for part in named))
        with self._reading() as db:  # one row (`hot_sql.cards`)
            listed = from_json(db.execute(select(func.json_group_array(entry))).scalar_one())
        return sorted(listed, key=lambda row: row["id"])

    def settled_ids(self, done: str, since: float) -> list[str]:
        """The ids `settled_done` names, without building their summaries."""
        return self._ids(queries.settled_ids(done, since))

    def ready(self, state: str, done: str, only: str | None = None) -> list[str]:
        """The ids of unarchived Tasks in `state` whose dependencies are all in `done`; `only` limits it to that id."""
        with self._reading() as db:
            params = {"state": state, **hot_sql.done_params(done)} | ({} if only is None else {"only": only})
            return [row[0] for row in db.exec_driver_sql(hot_sql.ready(only is not None), params)]

    def since(self, seq: int, limit: int = 1000) -> list[dict[str, Any]]:
        """Summaries of the Tasks changed after `seq`, archived ones included, in the order they changed."""
        return self._summaries(queries.since(seq, limit))

    def position(self) -> int:
        """The stream position of the newest change; 0 when no Task has one."""
        with self._reading() as db:
            return db.exec_driver_sql(hot_sql.POSITION).scalar() or 0

    def machine_tasks(self, machine: str, since: float | None = None) -> list[dict[str, Any]]:
        """Each agent `machine` holds that it placed at or after `since` (None: every one), as the page draws it."""
        return [agent for _, agent in self._machine_rows(machine, since)]

    def machine_task_ids(self, machine: str, since: float | None = None) -> list[str]:
        """The ids `machine` placed at or after `since` (None: every one), read without their records."""
        if machine in latest.MACHINES:
            return sorted(
                agent["id"] for agent in self._latest.agents(machine) if since is None or agent["active"] >= since
            )
        statement = select(_SUBJECT).where(machine_tasks.c.machine_id == machine_refs.id_of(machine))
        if since is not None:
            statement = statement.where(machine_tasks.c.active_on >= since)
        return self._ids(statement)

    def machine_task(self, machine: str, task: str) -> dict[str, Any] | None:
        """The agent `machine` holds for `task`, or None when it places none."""
        if machine in latest.MACHINES:
            return self._latest.get(machine, task) or self._latest_of_uuid(machine, task)
        with self._reading() as db:
            row = db.execute(_AGENT, {"machine": machine, "task": task}).first()
        return None if row is None else agent_of(row.machine, row.task, row)

    def task_steps(self, machine: str, task: str) -> list[dict[str, str]]:
        """Every step `machine` recorded for the task of a key, oldest first, as `{state, event}`: the whole history, where
        a row's trail keeps only the latest steps. A step recorded before states were kept has state `""`."""
        state = func.coalesce(machine_refs.key_of(machine_events.c.state_id), "").label("state")
        statement = (
            select(state, machine_events.c.event)
            .where(
                machine_events.c.task_id == task_uuid.of(task),
                machine_events.c.machine_id == machine_refs.id_of(machine),
            )
            .order_by(machine_events.c.occurred_on, machine_events.c.seq)
        )
        with self._reading() as db:
            return [{"state": row.state, "event": row.event} for row in db.execute(statement)]

    def newest_activity(self, machine: str, before: float) -> float | None:
        """When `machine` last placed a task or run, before `before`: its newest agent's activity, None when it has none."""
        if machine in latest.MACHINES:
            return max(
                (agent["active"] for agent in self._latest.agents(machine) if agent["active"] < before), default=None
            )
        with self._reading() as db:
            newest = db.execute(
                select(func.max(_mt.active_on)).where(
                    _mt.machine_id == machine_refs.id_of(machine), _mt.active_on < before
                )
            ).scalar()
        return None if newest is None else newest.timestamp()

    def machine_agents(self, machine: str, tasks: Collection[str]) -> dict[str, dict[str, Any]]:
        """The agent `machine` holds for each of `tasks` (keys) it places, by key: a batch of tasks to one read per
        500 of them."""
        if machine in latest.MACHINES:
            found = self._latest.many(machine, tasks)
            for task in tasks:
                if task not in found and (agent := self._latest_of_uuid(machine, task)):
                    found[task] = agent
            return found
        found: dict[str, dict[str, Any]] = {}
        for at in range(0, len(tasks := list(tasks)), 500):
            with self._reading() as db:
                keyed = task_uuid.tokens(db, tasks[at : at + 500])
                statement = select(func.coalesce(_mt.task_id, _mt.run).label("uuid"), *_MACHINE_COLUMNS).where(
                    _mt.machine_id == machine_refs.id_of(machine),
                    or_(_mt.task_id.in_(list(keyed)), _mt.run.in_(list(keyed))),
                )
                placed = db.execute(statement).all()
            for row in placed:
                for key in keyed[row.uuid]:
                    found[key] = agent_of(machine, key, row)
        return found

    def event_counts(self, machine: str, event: str, tasks: Collection[str]) -> dict[str, int]:
        """How many `event`s `machine` recorded for each of `tasks` that has any, by key, from the event rows a trail's cap
        never rotates out: a batch of tasks to one read per 500 of them."""
        found: dict[str, int] = {}
        for at in range(0, len(tasks := list(tasks)), 500):
            with self._reading() as db:
                keyed = task_uuid.tokens(db, tasks[at : at + 500])
                counted = db.execute(
                    select(machine_events.c.task_id, func.count())
                    .where(
                        machine_events.c.machine_id == machine_refs.id_of(machine),
                        machine_events.c.event == event,
                        machine_events.c.task_id.in_(list(keyed)),
                    )
                    .group_by(machine_events.c.task_id)
                ).all()
            for uuid, count in counted:
                found.update(dict.fromkeys(keyed[uuid], count))
        return found

    def task_events(self, task: str) -> dict[str, list[tuple[str, str | None, datetime, str, str | None]]]:
        """Every event the log holds of the task or run `task`, by machine and oldest first, as (event, state it left the task in,
        when, id, actor). A run no task holds has one only on `RUN_TRAIL_MACHINES`: any other keeps just its latest event."""
        c = machine_events.c
        kept_runs = [machine_refs.id_of(name) for name in sorted(RUN_TRAIL_MACHINES)]
        fields = (
            c.occurred_on,
            c.seq,
            machine_refs.name_of(c.machine_id),
            c.event,
            machine_refs.key_of(c.state_id),
            c.event_id,
            c.actor,
        )
        # one row holds them all: each row fetched waits for the GIL again, past 50 ms in a busy process
        statement = select(func.json_group_array(func.json_array(*fields))).where(
            or_(
                c.task_id == task_uuid.of(task),
                and_(c.run == task, c.task_id.is_(None), c.machine_id.in_(kept_runs)),
            )
        )
        with self._reading() as db:
            written = db.execute(statement).scalar_one()
        found: dict[str, list[tuple[str, str | None, datetime, str, str | None]]] = {}
        for at, _, machine, event, state, event_id, actor in sorted(from_json(written)):  # stored times sort as text
            found.setdefault(machine, []).append((event, state, cast(datetime, from_stored(at)), event_id, actor))
        return found

    def machine_lanes(
        self,
        since: float | None = None,
        keep_open: str | None = None,
        live_since: float | None = None,
        machine: str | None = None,
        only_task: str | None = None,
        part: tuple[int, int] | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Every machine's agents (`machine`: that one's alone; `only_task`: that Task's alone; `part`: `(n, of)`, one share of their tasks) placed at or after `since`, keyed by
        machine; a machine with none is absent.

        `keep_open` is the Board's done lane: an agent placed earlier stays while its Task is live (`queries.live`):
        unarchived and not done, or done at or after `live_since`.
        """
        lanes: dict[str, list[dict[str, Any]]] = {}
        for name, agent in self._machine_rows(machine, since, keep_open, live_since, only_task, part):
            lanes.setdefault(name, []).append(agent)
        return lanes

    def machine_arrays(
        self,
        shape: hot_sql.Shape,
        newest: int | None = None,
        since: float | None = None,
        keep_open: str | None = None,
        live_since: float | None = None,
        machine: str | None = None,
        part: tuple[int, int] | None = None,
        after: float | None = None,
        task: str | None = None,
    ) -> dict[str, tuple[str, int]]:
        """`machine_lanes` as the JSON a list of `shape` sends, each trail cut to its `newest` steps and those at or after
        `after`, of one `task` alone when it names one: every machine's rows joined by commas, and their count. SQLite
        writes them: fetching each row alone outlasts a read's 50 ms budget."""
        arrays: dict[str, tuple[str, int]] = {}
        if machine not in latest.MACHINES:
            placed = self._placed(machine, since, keep_open, live_since, task, part).subquery()
            written = literal_column(hot_sql.machine_rows(shape, newest, after))
            grouped = select(placed.c.machine, written.label("rows"), func.count().label("n")).group_by(
                placed.c.machine
            )
            with self._reading() as db:
                if task is None:
                    found = db.execute(grouped).all()
                else:  # one task's arrays are small: nested in one row, no machine costs its own wait for the GIL
                    one = grouped.subquery()
                    nested = func.json_group_array(func.json_array(one.c.machine, one.c.rows, one.c.n))
                    found = from_json(db.execute(select(nested)).scalar_one())
            arrays = {name: (joined, count) for name, joined, count in found}
        kept: dict[str, list[dict[str, Any]]] = {}
        for name, agent in self._latest_rows(machine, since, keep_open, live_since, task, part):
            kept.setdefault(name, []).append(agent)
        return arrays | {
            name: (",".join(_shaped(shape, name, a, newest, after) for a in agents), len(agents))
            for name, agents in kept.items()
        }

    def _placed(
        self,
        machine: str | None,
        since: float | None,
        keep_open: str | None = None,
        live_since: float | None = None,
        only_task: str | None = None,
        part: tuple[int, int] | None = None,
    ) -> Select | CompoundSelect:
        mt = machine_tasks.c
        statement = select(*_MACHINE_COLUMNS)
        if machine is not None:
            statement = statement.where(mt.machine_id == machine_refs.id_of(machine))
        if only_task is not None:
            statement = statement.where(or_(mt.task_id == task_uuid.of(only_task), mt.run == only_task))
        if part is not None:
            # a UUID ends in random digits, so a task keeps its part and the parts hold about as many rows each
            at, parts = part
            subject = func.coalesce(mt.task_id, mt.run)
            tail = func.coalesce(func.unicode(func.substr(subject, -2, 1)), 0) * 31 + func.unicode(
                func.substr(subject, -1)
            )
            statement = statement.where(tail % parts == at)
        if since is None:
            return statement
        if keep_open is None:
            return statement.where(mt.active_on >= since)
        if live_since is None:
            raise ValueError("keep_open needs live_since, the start of the live window")
        live = queries.live_uuids(keep_open, live_since)
        return _windowed(statement, live, since)

    def _machine_rows(
        self,
        machine: str | None,
        since: float | None,
        keep_open: str | None = None,
        live_since: float | None = None,
        only_task: str | None = None,
        part: tuple[int, int] | None = None,
    ) -> list[tuple[str, dict[str, Any]]]:
        found: Sequence[Any] = []
        if machine not in latest.MACHINES:
            params: dict[str, Any] = {}
            if (
                only_task is not None
                and machine is None
                and part is None
                and since is not None
                and keep_open
                and live_since is not None  # a missing window is refused by `_placed`, never read as the whole history
            ):
                statement = _placed_of(keep_open)
                params = {"task": only_task, "since": since, "live_since": live_since}
            else:
                statement = self._placed(machine, since, keep_open, live_since, only_task, part)
                if since is None:
                    statement = statement.order_by(_MACHINE_COLUMNS[0], _MACHINE_COLUMNS[1])
            with self._reading() as db:
                found = db.execute(statement, params).all()
            if since is not None:
                # Sorted here: an ORDER BY in the windowed SQL makes SQLite walk every row's `(machine, task_id)` index, not the `active_on` index.
                found = sorted(found, key=lambda row: row[:2])
        placed = [(row.machine, agent_of(row.machine, row.task, row)) for row in found]
        kept = self._latest_rows(machine, since, keep_open, live_since, only_task, part)
        return sorted(placed + kept, key=lambda row: (row[0], row[1]["id"])) if kept else placed

    def places(
        self,
        since: float | None = None,
        keep_open: str | None = None,
        live_since: float | None = None,
    ) -> list[tuple[str, str, str, float]]:
        """Each row `_placed` selects and the `latest` bucket holds as its machine, subject, state and the epoch it last
        moved: no trail, so the Star Map's first read counts and places its Tasks from them in a few milliseconds."""
        placed = self._placed(None, since, keep_open, live_since, None).subquery()
        with self._reading() as db:
            found = db.execute(select(placed.c.machine, placed.c.task, placed.c.state, epoch(placed.c.active_on))).all()
        kept = self._latest_rows(None, since, keep_open, live_since, None, None)
        return [tuple(row) for row in found] + [
            (name, agent["id"], agent["state"], agent["active"]) for name, agent in kept
        ]

    def _latest_of_uuid(self, machine: str, task: str) -> dict[str, Any] | None:
        """The agent `machine` holds for the task whose UUID is `task`: its row is under the key the task answers to."""
        if len(task) != _UUID_LENGTH:
            return None
        with self._reading() as db:
            key = db.execute(select(queries.ID).where(queries.UUID.in_((task,)))).scalar()
        return None if key is None else self._latest.get(machine, key)

    def _latest_rows(
        self,
        machine: str | None,
        since: float | None,
        keep_open: str | None,
        live_since: float | None,
        only_task: str | None,
        part: tuple[int, int] | None,
    ) -> list[tuple[str, dict[str, Any]]]:
        """The rows of the machines kept in the `latest` bucket that `_placed` would have selected: `machine`'s (None: all
        of them), placed at or after `since`, or of a live task when `keep_open` names the done lane."""
        names = latest.MACHINES if machine is None else latest.MACHINES & {machine}
        live: set[str] = set()
        if names and since is not None and keep_open is not None:
            with self._reading() as db:
                if only_task is None:
                    alive = select(func.json_group_array(queries.ID)).where(
                        queries.UUID.in_(queries.live_uuids(keep_open, live_since or 0))
                    )
                    live = set(json.loads(db.execute(alive).scalar_one()))
                else:
                    live = set(
                        db.execute(_live_of(keep_open), {"task": only_task, "live_since": live_since or 0}).scalars()
                    )
        return [
            (name, agent)
            for name in sorted(names)
            for agent in (
                self._latest.many(name, [only_task]).values()
                if only_task is not None
                else self._latest.agents(name, since, live)
            )
            if (part is None or zlib.crc32(agent["id"].encode()) % part[1] == part[0])
            and (since is None or agent["active"] >= since or agent["id"] in live)
        ]

    def _summaries(self, statement: Select[Any]) -> list[dict[str, Any]]:
        with self._reading() as db:
            return [
                {name: value.timestamp() if isinstance(value, datetime) else value for name, value in item.items()}
                for item in db.execute(statement).mappings()
            ]

    def _ids(self, statement: Select[Any]) -> list[str]:
        with self._reading() as db:
            return list(db.execute(statement).scalars())


def _shaped(
    shape: hot_sql.Shape, machine: str, agent: dict[str, Any], newest: int | None, after: float | None = None
) -> str:
    """`agent` as the JSON object of `shape` that `hot_sql.machine_rows` writes for a stored row, its trail cut to the
    `newest` steps and those at or after `after`."""
    fields = {
        "machine": machine,
        "id": agent["id"],
        "task": agent["id"],
        "title": agent["title"],
        "model": "",
        "state": agent["state"],
        "steps": agent["steps"],
        "active": iso(agent["active"]),
    }
    written: dict[str, Any] = {}
    for key, name, sub in shape:
        if sub is None:
            written[key] = fields[name]
            continue
        steps = agent["trail"] if newest is None else agent["trail"][max(len(agent["trail"]) - newest, 0) :]
        steps = steps if after is None else [step for step in steps if step["at"] >= after]
        written[key] = [{k: iso(step["at"]) if n == "at" else step.get(n) for k, n, _ in sub} for step in steps]
    return json.dumps(written, separators=(",", ":"))
