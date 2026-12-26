"""The read model's reads: what the page, the agent CLI, search and the Scheduler ask of the Task tables."""

import json
import sqlite3
from collections import Counter
from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from functools import cache
from typing import Any, cast

from pydantic_core import from_json
from sqlalchemy import (
    ColumnElement,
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
from starpulse.event_log.readmodel.tables import comments, machine_tasks, tasks
from starpulse.event_log.store.board_tables import TASK_MACHINE
from starpulse.event_log.tables import RUN_TRAIL_MACHINES, epoch, epoch_sql, from_stored, machine_events, stored
from starpulse.event_log.writer.client import send
from starpulse.event_log.writer.writes import StoreCardPulls

#: One primary-key seek on a modal's open, where the whole row's several statements compile and run for nothing it draws.
_STUB = (
    f"SELECT key AS id, id AS uuid, coalesce((SELECT s.label FROM machine_states AS s WHERE s.id = tasks.state_id), '') AS state, {epoch_sql('updated_on')} AS updated_on, {epoch_sql('archived_on')} AS archived_on, "
    f"{rows.ARCHIVED_SQL} AS archived, "
    "(SELECT s.key FROM machine_states AS s WHERE s.id = tasks.state_id) AS state_key, kind, size, labels, "
    f"{queries.holder_sql('tasks')} AS holder, "
    f"{queries.dependency_keys('tasks.id')} AS dependencies FROM tasks WHERE key = ? OR id = ?"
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

#: One machine's steps of one task in one row, built once: each row fetched, and each build, waits for the GIL.
_TASK_STEPS = select(
    func.json_group_array(
        func.json_array(
            machine_events.c.occurred_on,
            machine_events.c.seq,
            func.coalesce(machine_refs.key_of(machine_events.c.state_id), ""),
            machine_events.c.event,
        )
    )
).where(
    machine_events.c.task_id == task_uuid.of(bindparam("task")),
    machine_events.c.machine_id == machine_refs.id_of(bindparam("machine")),
)

_events = machine_events.c
#: Every event of one task or run in one row, built once, as `_TASK_STEPS` is.
_TASK_EVENTS = select(
    func.json_group_array(
        func.json_array(
            _events.occurred_on,
            _events.seq,
            machine_refs.name_of(_events.machine_id),
            _events.event,
            machine_refs.key_of(_events.state_id),
            _events.event_id,
            _events.actor,
        )
    )
).where(
    or_(
        _events.task_id == task_uuid.of(bindparam("task")),
        and_(
            _events.run == bindparam("task"),
            _events.task_id.is_(None),
            _events.machine_id.in_([machine_refs.id_of(name) for name in sorted(RUN_TRAIL_MACHINES)]),
        ),
    )
)


def _grouped(shape: hot_sql.Shape, placed: Select | CompoundSelect) -> Select:
    """`placed`'s rows as one JSON text and a count for each machine."""
    rows_of = placed.subquery()
    written = literal_column(hot_sql.machine_rows(shape))
    return select(rows_of.c.machine, written.label("rows"), func.count().label("n")).group_by(rows_of.c.machine)


@cache
def _task_arrays(shape: hot_sql.Shape) -> Select:
    """One task's `_grouped` rows on every machine, built once a shape and nested in one row, so no machine costs its own
    wait for the GIL."""
    named = or_(_mt.task_id == task_uuid.of(bindparam("task")), _mt.run == bindparam("task"))
    one = _grouped(shape, select(*_MACHINE_COLUMNS).where(named)).subquery()
    return select(func.json_group_array(func.json_array(one.c.machine, one.c.rows, one.c.n)))


def _placed_params(drawn: Collection[str], done: str, found: Iterable[tuple[str, Mapping[str, Any]]]) -> dict[str, Any]:
    """What a statement over `hot_sql`'s placed rows binds: the machines `drawn`, and `found`, the `latest` bucket's rows."""
    held = [
        [name, a["id"], a["state"], a["steps"], stored(a["active"])]  # title and model follow from the first two
        for name, a in found
        if name in drawn
    ]
    drawn_json = json.dumps([name for name in drawn if name not in latest.MACHINES])
    return hot_sql.done_params(done) | {"drawn": drawn_json, "held": json.dumps(held)}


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

    def tasks(self, ids: Collection[str], *, with_comments: bool = True) -> dict[str, Row]:
        """`task` of each of `ids` a Task is stored under, spelled as stored, read together (`rows.load_many`)."""
        with self._reading() as db:
            return rows.load_many(db, ids, with_comments=with_comments)

    def comments_page(
        self, uuid: str, kept: Callable[[ColumnElement[str]], list[ColumnElement[bool]]], after: int, limit: int
    ) -> tuple[list[Mapping[str, Any]], int]:
        """The first `limit` stored comments past number `after` of the Task `uuid` that meet the conditions `kept`
        makes of the actor column, oldest first, and how many meet them in all."""
        c = comments.c
        held = [c.task_id == uuid, *kept(c.actor)]
        read = select(c.n, c.at, c.actor, c.text, c.created, c.park_note).where(*held, c.n > after)
        with self._reading() as db:
            found = db.execute(read.order_by(c.n).limit(limit)).mappings().all()
            return list(found), db.execute(select(func.count()).select_from(comments).where(*held)).scalar_one()

    def stub(self, task_id: str) -> Mapping[str, Any] | None:
        """The id, UUID, archived flag, state, holder, kind, size, labels, dependency keys and last change of the Task
        `task` finds, without the criteria and comments of its whole row."""
        with self._reading() as db:
            found = db.exec_driver_sql(_STUB, (task_id, task_id)).mappings().first()
        if found is None:
            return self.task(task_id)
        return dict(found) | {  # as `task` gives them
            "uuid": found["uuid"] if rows.UUID.fullmatch(found["uuid"]) else "",
            "labels": fixed_sql.loads(found["labels"] or "[]"),
            "dependencies": fixed_sql.loads(found["dependencies"]),
        }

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

    def open_values(self, done: str, column: str) -> list[tuple[str, Any]]:
        """The open Tasks' ids, each with its `column` and nothing else, in id order."""
        with self._reading() as db:
            return [(task, value) for task, value in db.execute(queries.open_values(done, column))]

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
        """Up to `limit` of the Tasks `selection` keeps past `after`, in the list's order, each its card's UTF-8 JSON of
        `shape` and the row parts the feed draws the rest of its fields from."""
        sql, bound = hot_sql.page(shape, selection, after)
        with self._selecting(selection) as db:
            params = {
                **bound,
                "since": stored(since),
                "attention": attention,
                "limit": limit,
                **hot_sql.done_params(done),
            }
            texts, held, editable = db.exec_driver_sql(sql, params).one()
        if not texts:
            return []
        cards = texts.split(b"\x1e")
        if editable is not None:
            cards = [
                b'%s,"etag":"%s"}' % (card[:-1], hot_sql.etag_of(fields).encode())
                for card, fields in zip(cards, editable.split(b"\x1e"), strict=True)
            ]
        found = zip(from_json(held), cards, strict=True)
        ordered = sorted(found, key=lambda row: row[0][0])
        if selection.newest_first:
            ordered.sort(key=lambda row: row[0][-1], reverse=True)  # a stable sort: a tie stays in id order
        return [hot_sql.CardRow(card, *item[:-1]) for item, card in ordered]

    def every(
        self, done: str, since: float, shape: hot_sql.Shape, selection: hot_sql.Selection
    ) -> tuple[list[bytes], list[list[Any]]]:
        """Every Task `selection` keeps, in the list's order: each one's card of `shape`, and its kind, size and model."""
        sql, bound = hot_sql.every(shape, selection)
        with self._selecting(selection) as db:
            params = {**bound, "since": stored(since), **hot_sql.done_params(done)}
            texts, profiles = db.exec_driver_sql(sql, params).one()
        return (texts.split(b"\x1e"), from_json(profiles)) if texts else ([], [])

    def etag(self, task_id: str) -> str | None:
        """The `etag` of the Task `task_id`, None when no row holds it."""
        with self._reading() as db:
            editable = db.exec_driver_sql(hot_sql.EDITABLE_OF_KEY, (task_id,)).scalar()
        return None if editable is None else hot_sql.etag_of(editable)

    def count(self, done: str, since: float, selection: hot_sql.Selection) -> int:
        """How many Tasks `selection` keeps."""
        sql, bound = hot_sql.count(selection)
        with self._selecting(selection) as db:
            return db.exec_driver_sql(sql, {**bound, "since": stored(since), **hot_sql.done_params(done)}).scalar_one()

    @contextmanager
    def _selecting(self, selection: hot_sql.Selection) -> Generator[Connection]:
        with self._reading() as db:
            needles = [selection.q] + [term.value for group in selection.terms for term in group if term.field == "q"]
            if any(needle is not None and not needle.isascii() for needle in needles):
                driver = cast(sqlite3.Connection, db.connection.driver_connection)
                driver.create_function("py_lower", 1, str.lower, deterministic=True)
            yield db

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
            bound = (json.dumps(list(uuids)), json.dumps(list(roles)))
            for task, role, ref in db.exec_driver_sql(hot_sql.LINKED, bound):
                found.setdefault(task, []).append((role, ref))
        return found

    def links(self, uuid: str) -> list[dict[str, Any]]:
        """Every link of the task with UUID `uuid`, of any role, oldest first, as stored."""
        with self._reading() as db:
            found = db.exec_driver_sql(hot_sql.LINKS, (uuid,))
            return [{"role": role, "ref": ref, "requestedBy": by, "at": at} for role, ref, by, at in found]

    def citing(self, ref: str, any_case: bool = False) -> list[str]:
        """The ids of open Tasks with a `delivers` or `cites` link to the change `ref`, in id order."""
        return self._ids(queries.citing(ref, any_case))

    def citers(self, refs: Collection[str], done: str | None = None) -> list[str]:
        """The ids of Tasks with a `cites` link to any of `refs`, archived or not, less those in the `done` lane."""
        return self._ids(queries.citers(refs, done))

    def cited(self) -> list[str]:
        """The ids of open Tasks with a `delivers` or `cites` link to any change, in id order."""
        return self._ids(queries.cited())

    def linking(self, ref: str) -> list[str]:
        """The ids of Tasks, archived or not, with a `delivers` or `cites` link to the change `ref`, in id order."""
        return self._ids(queries.linking(ref))

    def drawing_open_prs(self) -> list[str]:
        """The ids of Tasks, archived or not, whose row draws a pull request open, in id order."""
        return self._ids(queries.drawing_open_prs())

    def uuids(self, ids: Collection[str]) -> dict[str, str]:
        """The UUID of each of the Tasks `ids` keys, by key, archived Tasks included; a key that names none is absent."""
        found = select(tasks.c.id, tasks.c.uuid).where(tasks.c.id.in_(list(ids)))
        with self._reading() as db:
            return {key: uuid for key, uuid in db.execute(found)}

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
        if send(self._engine.url.database, StoreCardPulls(prs=dict(prs))) is not None:
            return
        with self._engine.begin() as db:
            card_fields.store_prs(db, prs)

    def held_tasks(self, finished: bool = False) -> list[tuple[str, str, str | None]]:
        """The key, State label and State key of each open Task; with `finished`, of each unarchived one."""
        with self._reading() as db:
            return [(row.task, row.state, row.state_key) for row in db.execute(queries.held_tasks(finished))]

    def held_done(self, done: str) -> list[str]:
        """The ids of unarchived Done Tasks of any age, in id order."""
        return self._ids(queries.held_done(done))

    def finished(self, ids: Collection[str]) -> set[str]:
        """The ids among `ids` of Tasks a dependency no longer waits on: archived, or ended however long ago."""
        with self._reading() as db:
            return set(db.exec_driver_sql(*hot_sql.finished(ids)).scalars())

    def done_with_source(self, source: str, done: str) -> list[str]:
        """The ids of the Tasks in a done lane, archived or not, filed under `source`, in id order."""
        return self._ids(queries.done_with_source(source, done))

    def filed_under(self, source_prefix: str, ids: Collection[str]) -> set[str]:
        """The ids among `ids` of Tasks filed under a source opening with `source_prefix`."""
        return set(self._ids(queries.filed_under(source_prefix, ids)))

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
        """How many Tasks of the Archived lane were archived at or after `since`."""
        with self._reading() as db:
            return db.execute(queries.archived_since(since)).scalar_one()

    def settled_done(self, done: str, since: float, only: str | None = None) -> list[dict[str, Any]]:
        """The Done Tasks completed or archived at or after `since`, in id order; `only` limits them to one."""
        found = queries.settled_done(done, since, only).subquery()
        values = {column.name: column for column in found.c} | {
            "labels": func.json(found.c.labels),
            "updated_on": func.json(func.printf("%!.17g", epoch(found.c.updated_on))),
        }
        entry = func.json_object(*(part for named in values.items() for part in named))
        with self._reading() as db:  # one row (`hot_sql.page`)
            listed = from_json(db.execute(select(func.json_group_array(entry))).scalar_one())
        return sorted(listed, key=lambda row: row["id"])

    def settled_ids(self, done: str, since: float) -> list[str]:
        """The ids `settled_done` names, without building their summaries."""
        return self._ids(queries.settled_ids(done, since))

    def ready(self, state: str, only: str | None = None) -> list[str]:
        """The ids of open Tasks in `state` whose dependencies have all ended; `only` limits it to that id."""
        with self._reading() as db:
            params = {"state": state, "machine": TASK_MACHINE} | ({} if only is None else {"only": only})
            return [row[0] for row in db.exec_driver_sql(hot_sql.ready(only is not None), params)]

    def ready_among(self, ids: Collection[str]) -> set[str]:
        """The ids among `ids` of open Tasks whose dependencies have all ended, in one read however many."""
        if not ids:
            return set()
        with self._reading() as db:
            return set(db.exec_driver_sql(*hot_sql.ready_among(ids)).scalars())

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
        with self._reading() as db:
            written = db.execute(_TASK_STEPS, {"machine": machine, "task": task}).scalar_one()
        # stored times sort as text, and `seq` is unique
        return [{"state": state, "event": event} for _, _, state, event in sorted(from_json(written))]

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
        """The agent `machine` holds for each of `tasks` (keys) it places, by key."""
        return self.agents_by_machine((machine,), tasks)[machine]

    def agents_by_machine(
        self, machines: Collection[str], tasks: Collection[str]
    ) -> dict[str, dict[str, dict[str, Any]]]:
        """The agent each of `machines` holds for each of `tasks` (keys) it places, by machine in the order given, then
        by key: a batch of tasks to one read of every stored machine per 500 of them."""
        found: dict[str, dict[str, dict[str, Any]]] = {machine: {} for machine in machines}
        for machine in found.keys() & latest.MACHINES:
            agents = found[machine] = self._latest.many(machine, tasks)
            for task in tasks:
                if task not in agents and (agent := self._latest_of_uuid(machine, task)):
                    agents[task] = agent
        stored = [machine for machine in found if machine not in latest.MACHINES]
        tasks = list(tasks) if stored else []
        # one machine alone keeps the equality: an `IN` list costs its read more on every call
        on_stored = (
            _mt.machine_id == machine_refs.id_of(stored[0])
            if len(stored) == 1
            else _mt.machine_id.in_(machine_refs.ids_of(stored))
        )
        for at in range(0, len(tasks), 500):
            with self._reading() as db:
                keyed = task_uuid.tokens(db, tasks[at : at + 500])
                statement = select(func.coalesce(_mt.task_id, _mt.run).label("uuid"), *_MACHINE_COLUMNS).where(
                    on_stored,
                    or_(_mt.task_id.in_(list(keyed)), _mt.run.in_(list(keyed))),
                )
                placed = db.execute(statement).all()
            for row in placed:
                for key in keyed[row.uuid]:
                    found[row.machine][key] = agent_of(row.machine, key, row)
        return found

    def task_events(
        self, task: str, machine: str | None = None
    ) -> dict[str, list[tuple[str, str | None, datetime, str, str | None]]]:
        """Every event the log holds of the task or run `task` (`machine`: that one's alone), by machine and oldest first, as
        (event, state it left the task in, when, id, actor). A run no task holds has one only on `RUN_TRAIL_MACHINES`: any
        other keeps just its latest event."""
        statement, params = _TASK_EVENTS, {"task": task}
        if machine is not None:
            statement = statement.where(_events.machine_id == machine_refs.id_of(bindparam("machine")))
            params["machine"] = machine
        # one row holds them all: each row fetched waits for the GIL again, past 50 ms in a busy process
        with self._reading() as db:
            written = db.execute(statement, params).scalar_one()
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
    ) -> dict[str, list[dict[str, Any]]]:
        """Every machine's agents (`machine`: that one's alone; `only_task`: that Task's alone) placed at or after `since`, keyed by
        machine; a machine with none is absent.

        `keep_open` is the Board's done lane: an agent placed earlier stays while its Task is live (`queries.live`):
        unarchived and not done, or done at or after `live_since`.
        """
        lanes: dict[str, list[dict[str, Any]]] = {}
        for name, agent in self._machine_rows(machine, since, keep_open, live_since, only_task):
            lanes.setdefault(name, []).append(agent)
        return lanes

    def machine_arrays(
        self,
        shape: hot_sql.Shape,
        since: float | None = None,
        keep_open: str | None = None,
        live_since: float | None = None,
        machine: str | None = None,
        task: str | None = None,
        open_outside: str | None = None,
    ) -> dict[str, tuple[str, int]]:
        """`machine_lanes` as the JSON a list of `shape` sends, of one `task` alone when it names one: every machine's rows
        joined by commas, and their count. SQLite writes them: fetching each row alone outlasts a read's 50 ms budget.
        `open_outside` names the done lane and keeps the rows of open Tasks alone (`queries.open_task`), with no window."""
        arrays: dict[str, tuple[str, int]] = {}
        if machine not in latest.MACHINES:
            with self._reading() as db:
                if task is not None and (machine, since, open_outside) == (None, None, None):
                    found = from_json(db.execute(_task_arrays(shape), {"task": task}).scalar_one())
                else:
                    placed = self._placed(machine, since, keep_open, live_since, task, open_outside)
                    found = db.execute(_grouped(shape, placed)).all()
            arrays = {name: (joined, count) for name, joined, count in found}
        kept: dict[str, list[dict[str, Any]]] = {}
        rows = (
            self._latest_rows(machine, since, keep_open, live_since, task)
            if open_outside is None
            else self._latest_open(machine, open_outside)
        )
        for name, agent in rows:
            kept.setdefault(name, []).append(agent)
        return arrays | {
            name: (",".join(_shaped(shape, name, a) for a in agents), len(agents)) for name, agents in kept.items()
        }

    def rows_page(
        self,
        drawn: Collection[str],
        done: str,
        machine: str | None,
        after: tuple[str, str],
        size: int,
        since: float | None = None,
    ) -> tuple[bytes, int, tuple[str, str] | None]:
        """A page of the rows on the machines `drawn` (`machine` alone when named) in (machine, id) order past `after`, in
        one statement: the `/api/v1` rows as a JSON array, how many rows there are in all, and the place of the page's last
        row when more follow it. They are the open Tasks' rows, or with `since` those `machine_arrays` keeps from then."""
        if since is None:
            found, statement = self._latest_open(machine, done), hot_sql.OPEN_ROWS_PAGE
        else:
            found = self._latest_rows(machine, since, done or None, since, None)
            statement = hot_sql.WINDOW_ROWS_PAGE
        params = _placed_params(drawn, done, found) | {
            "since": None if since is None else stored(since),
            "after_machine": after[0],
            "after_id": after[1],
            "size": size,
        }
        with self._reading() as db:
            page, total, remaining, last = db.exec_driver_sql(statement, params).one()
        place = cast("tuple[str, str]", tuple(json.loads(last))) if (remaining or 0) > size else None
        return page, total, place

    def open_map_rows(self, drawn: Collection[str], done: str) -> bytes:
        """Every open Task's rows on the machines `drawn`, as the `/api/v1/starMap` rows' JSON array."""
        params = _placed_params(drawn, done, self._latest_open(None, done))
        with self._reading() as db:
            return db.exec_driver_sql(hot_sql.OPEN_MAP_ROWS, params).scalar_one()

    def row_counts(self, drawn: Collection[str], done: str, since: float) -> list[tuple[str, str, int, int]]:
        """How many of the rows `machine_arrays` keeps from `since` sit in each state of each machine `drawn`, and how many
        of those are runs of no Task, as (machine, state, count, runs) in order."""
        held = [
            (name, agent["state"], agent["id"])
            for name, agent in self._latest_rows(None, since, done or None, since, None)
            if name in drawn
        ]
        found = Counter((name, state) for name, state, _ in held)
        params = hot_sql.done_params(done) | {
            "since": stored(since),
            "drawn": json.dumps([name for name in drawn if name not in latest.MACHINES]),
        }
        with self._reading() as db:
            of_tasks = task_uuid.uuids(db, {id_ for _, _, id_ in held})
            runs = Counter((name, state) for name, state, id_ in held if id_ not in of_tasks)
            for name, state, count, of_none in db.exec_driver_sql(hot_sql.WINDOW_COUNTS, params).all():
                found[name, state] += count
                runs[name, state] += of_none
        return [(*place, count, runs[place]) for place, count in sorted(found.items())]

    def _placed(
        self,
        machine: str | None,
        since: float | None,
        keep_open: str | None = None,
        live_since: float | None = None,
        only_task: str | None = None,
        open_outside: str | None = None,
    ) -> Select | CompoundSelect:
        mt = machine_tasks.c
        statement = select(*_MACHINE_COLUMNS)
        if machine is not None:
            statement = statement.where(mt.machine_id == machine_refs.id_of(machine))
        if only_task is not None:
            statement = statement.where(or_(mt.task_id == task_uuid.of(only_task), mt.run == only_task))
        if open_outside is not None:
            opened = select(queries.tasks.c.uuid).where(queries.open_task(open_outside))
            statement = statement.where(mt.task_id.in_(opened))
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
    ) -> list[tuple[str, dict[str, Any]]]:
        found: Sequence[Any] = []
        if machine not in latest.MACHINES:
            params: dict[str, Any] = {}
            if (
                only_task is not None
                and machine is None
                and since is not None
                and keep_open
                and live_since is not None  # a missing window is refused by `_placed`, never read as the whole history
            ):
                statement = _placed_of(keep_open)
                params = {"task": only_task, "since": since, "live_since": live_since}
            else:
                statement = self._placed(machine, since, keep_open, live_since, only_task)
                if since is None:
                    statement = statement.order_by(_MACHINE_COLUMNS[0], _MACHINE_COLUMNS[1])
            with self._reading() as db:
                found = db.execute(statement, params).all()
            if since is not None:
                # Sorted here: an ORDER BY in the windowed SQL makes SQLite walk every row's `(machine, task_id)` index, not the `active_on` index.
                found = sorted(found, key=lambda row: row[:2])
        placed = [(row.machine, agent_of(row.machine, row.task, row)) for row in found]
        kept = self._latest_rows(machine, since, keep_open, live_since, only_task)
        return sorted(placed + kept, key=lambda row: (row[0], row[1]["id"])) if kept else placed

    def _latest_of_uuid(self, machine: str, task: str) -> dict[str, Any] | None:
        """The agent `machine` holds for the task whose UUID is `task`: its row is under the key the task answers to."""
        if len(task) != _UUID_LENGTH:
            return None
        with self._reading() as db:
            key = db.execute(select(queries.ID).where(queries.UUID.in_((task,)))).scalar()
        return None if key is None else self._latest.get(machine, key)

    def open_keys(self, done: str) -> set[str]:
        """The keys of the open Tasks (`queries.open_task`)."""
        held = select(func.json_group_array(queries.ID)).where(queries.open_task(done))
        with self._reading() as db:  # one row: each row fetched waits for the GIL
            return set(json.loads(db.execute(held).scalar_one()))

    def _latest_open(self, machine: str | None, done: str) -> list[tuple[str, dict[str, Any]]]:
        """The rows of the machines kept in the `latest` bucket that open Tasks hold (`machine`'s alone when named)."""
        names = latest.MACHINES if machine is None else latest.MACHINES & {machine}
        keys = sorted(self.open_keys(done)) if names else []
        return [(name, agent) for name in sorted(names) for agent in self._latest.many(name, keys).values()]

    def _latest_rows(
        self,
        machine: str | None,
        since: float | None,
        keep_open: str | None,
        live_since: float | None,
        only_task: str | None,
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
            if (since is None or agent["active"] >= since or agent["id"] in live)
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


def _shaped(shape: hot_sql.Shape, machine: str, agent: dict[str, Any]) -> str:
    """`agent` as the JSON object of `shape` that `hot_sql.machine_rows` writes for a stored row."""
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
        written[key] = [
            {k: iso(step["at"]) if n == "at" else step.get(n) for k, n, _ in sub} for step in agent["trail"]
        ]
    return json.dumps(written, separators=(",", ":"))
