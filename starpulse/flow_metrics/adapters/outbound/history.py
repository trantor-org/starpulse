"""StarPulse's history store: a task's paths, kept past the streams' trim, in a SQLite database.

`database_url` in the config names the SQLite database; without one it is a file beside the config.
StarPulse owns these tables and creates them on first use.

A consumer copies `machine:events` (every entry, task- or run-keyed) into it, a board adapter that reads a
stream may record each lane change it reads. It also keeps the step graphs `push_runs` learns from the pushed run
events, so a restart restores them.
`POST /graphql` reads the paths back through `lane_path` and `machine_path`.
"""

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from contextlib import nullcontext
from typing import Any

from sqlalchemy import (
    Column,
    bindparam,
    Connection,
    Engine,
    Float,
    Index,
    Integer,
    String,
    Table,
    Text,
    create_engine,
    func,
    or_,
    select,
    union_all,
    update,
)
from sqlalchemy import event as sa_event
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import OperationalError

from starpulse.event_log import events as machine_events
from starpulse.event_log import lane_events
from starpulse.event_log.checkpoints import Checkpoints
from starpulse.event_log.event_log import WAL_SIZE_LIMIT, Entry, EventLog, insert_event
from starpulse.event_log.lane_import import Change
from starpulse.event_log.migrate import require_migrated
from starpulse.event_log.readmodel import fold, task_uuid
from starpulse.event_log.store import EventStore
from starpulse.event_log.store.machine_registry import TASK_MACHINE, recorded_version
from starpulse.event_log.tables import LATEST_ONLY_MACHINES, latest_events as _latest_events
from starpulse.event_log.tables import machine_events as _machine_events
from starpulse.event_log.tables import metadata
from starpulse.event_log.wake import RETRY_DELAY, StopEvent
from starpulse.flow_metrics.adapters.outbound import daily_report, stays, summaries  # noqa: F401 - declares the dead step-summaries table until a migration drops it
from starpulse.flow_metrics.adapters.outbound.stays import of_tasks as task_stays
from starpulse.flow_metrics.adapters.outbound.traces import of_task as task_traces
from starpulse.machine_engine.model.transitions import Table as Transitions
from starpulse.machine_engine.model.board_lanes import lane_id

__all__ = ["HistoryStore", "machine_row", "machine_steps"]

logger = logging.getLogger(__name__)

#: The flow a lane change is reported under, as the daily report, stays and trajectory points name the Board.
_BOARD_FLOW = "board"

#: How long a write waits on another process's write lock, in seconds. Every worker opens the store at `serve` start,
#: and one migrating a large history holds the lock for seconds.
_SQLITE_BUSY_TIMEOUT = 60.0
#: How many event ids one statement asks the lane history for, under SQLite's limit on bound parameters.
_TASKS_PER_QUERY = 500
#: Entries the recorder writes under one write lock: enough to outpace the log while other writers hold the lock most
#: of the time, few enough that its own hold stays short.
_RECORD_BATCH = 20

_lane_changes = Table(
    "starpulse_lane_changes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("event_id", String, nullable=False, unique=True),
    Column("old_status", String),
    Column("new_status", String, nullable=False),
    Column("observed_at", Float, nullable=False),
    Column("actor", String),
    Column("task_uuid", String, nullable=False),
    Column("machine_version", String),
    Index("ix_starpulse_lane_changes_task_uuid", "task_uuid", "observed_at"),
)
_learned_steps = Table(
    "starpulse_learned_steps",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("workflow", String, nullable=False),
    Column("step", String, nullable=False),
    Column("depends", Text, nullable=False),
    Index("ux_starpulse_learned_steps", "workflow", "step", unique=True),
)
#: A path's order: by time, and the earlier insert first when two rows share one.
_LANE_ORDER = (_lane_changes.c.observed_at, _lane_changes.c.id)
_STEP_ORDER = (_machine_events.c.occurred_at, _machine_events.c.id)
#: The UUID of the task a written row names, built once for the same reason.
_TASK_UUID = task_uuid.of(bindparam("task_key"))
#: A key's newest row on a machine, the later of its newest by task and by run: each read in index order, and built
#: once, since building the `task_uuid.of` lookup per call cost more than running it.
_NEWER = union_all(
    *(
        select(*_STEP_ORDER, _machine_events.c.state)
        .where(match == value, _machine_events.c.machine == bindparam("machine"))
        .order_by(*(o.desc() for o in _STEP_ORDER))
        .limit(1)
        .subquery()
        .select()
        for match, value in (
            (_machine_events.c.task_uuid, task_uuid.of(bindparam("key"))),
            (_machine_events.c.run, bindparam("key")),
        )
    )
).subquery()
_NEWEST = select(_NEWER).order_by(_NEWER.c.occurred_at.desc(), _NEWER.c.id.desc()).limit(1)


#: A task's last lane: its latest observation, the later insert on a tie.
def _last_lane(db: Connection, task: str, source_name: str | None) -> tuple[str, float] | None:
    """The status and time of the task's latest lane change; with a `source_name`, of the change that source sent."""
    c = _lane_changes.c
    query = (
        select(c.new_status, c.observed_at)
        .where(c.task_uuid == task_uuid.of(task))
        .order_by(c.observed_at.desc(), c.id.desc())
        .limit(1)
    )
    if source_name is not None:
        query = query.where(c.event_id.startswith(f"{source_name}/", autoescape=True))
    row = db.execute(query).first()
    return None if row is None else (row[0], row[1])


def _holds_move(db: Connection, task: str, source_name: str | None, status: str, at: float) -> bool:
    """Whether the history holds the task's move into `status` at `at`: a second writer of the move adds nothing."""
    c = _lane_changes.c
    query = select(c.id).where(c.task_uuid == task_uuid.of(task), c.new_status == status, c.observed_at == at).limit(1)
    if source_name is not None:
        query = query.where(c.event_id.startswith(f"{source_name}/", autoescape=True))
    return db.execute(query).first() is not None


def _rechain(db: Connection, tasks: Iterable[str]) -> None:
    """Chain each task's rows, per source, off the row before them: imported rows older than live ones sit in front."""
    c = _lane_changes.c
    held = select(c.id, c.task_uuid, c.event_id, c.old_status, c.new_status).where(
        c.task_uuid.in_([task_uuid.of(task) for task in tasks])
    )
    rows = db.execute(held.order_by(c.task_uuid, *_LANE_ORDER))
    before: dict[tuple[str, str], str | None] = {}
    for id_, uuid, event_id, old, new in rows.all():
        key = uuid, event_id.partition("/")[0] if "/" in event_id else ""
        if old != before.get(key):
            db.execute(update(_lane_changes).where(c.id == id_).values(old_status=before.get(key)))
        before[key] = new


def _held_ids(db: Connection, event_ids: list[str]) -> set[str]:
    """The `event_ids` the lane history holds."""
    c = _lane_changes.c
    held: set[str] = set()
    for start in range(0, len(event_ids), _TASKS_PER_QUERY):
        held.update(
            db.execute(select(c.event_id).where(c.event_id.in_(event_ids[start : start + _TASKS_PER_QUERY]))).scalars()
        )
    return held


def lane_changes(rows: list[tuple[float, str | None, str, str | None]]) -> list[dict]:
    """`{at, from, to}` for each `(at, old, new, actor)` row that changed lane, with `by` where a write named its actor."""
    return [
        {"at": at, "from": old, "to": new, **({"by": actor} if actor else {})}
        for at, old, new, actor in rows
        if old != new
    ]


def _after(table: Transitions, before: str, event: str, stored: str | None) -> str:
    """Where `event` leaves a task that stood in `before`: the state stored with the row, else where `table` places it."""
    return stored if stored is not None else table.target(before, event) or before


def machine_steps(
    machine: dict, rows: list[tuple[float, str]] | list[tuple[float, str, str | None]]
) -> tuple[list[dict], int]:
    """A task's `(at, event)` rows on `machine`, oldest first, as `{at, event, state}` and their count.

    Each event is placed by the rule the machine level uses (`domain.transitions.Table.target`), so a trace that starts
    mid-life or lacks the judged events still reaches where the task is. A row is never dropped: one the machine
    cannot place leaves the task where it was, so the count is the row count. A row may carry a third item, the state
    stored when it was recorded, which is used as it is.
    """
    table = Transitions(machine)
    path: list[dict] = []
    state = table.initial
    for at, event, *stored in rows:
        state = _after(table, state, event, stored[0] if stored else None)
        path.append({"at": at, "event": event, "state": state})
    return path, len(path)


def machine_row(entry_id: str, fields: Mapping[str, Any]) -> dict[str, Any]:
    """The store row of the machine event whose stream entry `entry_id` holds `fields`."""
    return {
        "event_id": fields.get("event_id") or entry_id,
        "run": fields.get("run"),
        "machine": fields["machine"],
        "event": fields["event"],
        "actor": fields.get("actor"),
        "occurred_at": float(fields["time"]),
        "sha": (fields.get("data") or {}).get("sha"),
    }


def _sqlite_tune(dbapi_connection: Any, _record: Any) -> None:
    """Bound the -wal file, skip the per-commit -wal fsync and refresh the planner statistics, as each pooled connection opens.

    The server exits without disposing its pool, so a connection-close hook never runs; opening is when SQLite's own
    guidance runs `optimize`, and 0x10000 makes it look at every table, not only those this connection has touched.
    """
    dbapi_connection.execute(f"PRAGMA journal_size_limit={WAL_SIZE_LIMIT}")
    dbapi_connection.execute("PRAGMA synchronous=NORMAL")
    dbapi_connection.execute("PRAGMA optimize=0x10002")


class HistoryStore:
    """The history in one database; consumer threads write and request threads read, each through its own connection.

    `machines` are the machines the page draws, which place a task's events on its path. `retention_days` is the age
    past which `task_events` reads nothing, as the event log prunes (None: no cutoff).
    """

    def __init__(
        self, url: str, machines: Mapping[str, dict], engine: Engine | None = None, *, retention_days: int | None = None
    ) -> None:
        self.engine = engine or create_engine(url, connect_args={"timeout": _SQLITE_BUSY_TIMEOUT})
        sa_event.listen(self.engine, "connect", _sqlite_tune)
        self._machines = machines
        self._retention = None if retention_days is None else retention_days * 86400.0
        require_migrated(self.engine)

    def _insert(self, table: Table):
        return sqlite.insert(table)

    @property
    def checkpoints(self) -> Checkpoints:
        """How far each reader of the log got, so a restart resumes after the last entry it recorded."""
        return Checkpoints(self.engine)

    def record_machine(self, entry_id: str, fields: dict, *, cursor: int | None = None) -> None:
        """Write one machine event; one the store already holds is a no-op.

        `cursor`, the event's id in the log, is saved in the same transaction, so the store never holds an event
        its cursor has not passed or a cursor past an event it lacks. An event timed before `EARLIEST_TIME` is a
        fixture's, not a run: it is not written, and its cursor still passes.
        """
        with self.engine.begin() as db:
            self._write_machine(db, entry_id, fields)
            if cursor is not None:
                self.checkpoints.save(machine_events.STREAM, cursor, conn=db)

    def record_machines(self, entries: Sequence[Entry]) -> None:
        """Write the log's `entries` and the last one's cursor in one transaction, so a backlog waits for the write
        lock once and not once for each entry. One entry that cannot be written leaves none of them written."""
        with self.engine.begin() as db:
            for entry in entries:
                self._write_machine(db, entry.event_id, entry.fields)
            self.checkpoints.save(machine_events.STREAM, entries[-1].id, conn=db)

    def _write_machine(self, db: Connection, entry_id: str, fields: dict) -> None:
        task = fields.get("task")
        row = machine_row(entry_id, fields)
        if row["occurred_at"] < machine_events.EARLIEST_TIME:
            logger.warning(
                "history: machine event %s timed %s is before %s, not recorded",
                row["event_id"],
                row["occurred_at"],
                machine_events.EARLIEST_TIME,
            )
        elif row["machine"] in LATEST_ONLY_MACHINES:
            self._keep_latest(db, task, row)
        else:
            state, before = self._entered(db, task, row)
            stamp = {"task_uuid": _TASK_UUID, "state": state, "machine_version": recorded_version(db, row["machine"])}
            insert = self._insert(_machine_events).values(row | stamp).on_conflict_do_nothing()
            written = db.execute(insert, {"task_key": task})
            if written.rowcount:
                at = row["occurred_at"]
                seconds = 0.0 if before is None else at - before[0]
                daily_report.add(db, row["machine"], at, "" if before is None else before[1], state or "", seconds)
                if task and state is not None:
                    stays.enter(db, task, row["machine"], state, at, before)

    def _keep_latest(self, db: Connection, task: str | None, row: dict) -> None:
        """Replace the row of the event's name with it, unless the row holds that event or a newer one; count the move.

        The state is placed from the newest row of the machine for the task or run, and the move's length runs from it."""
        key = task or row["run"]
        if key is None:
            return
        c = _latest_events.c
        mine = (or_(c.task_uuid == task_uuid.of(key), c.run == key), c.machine == row["machine"])
        same = db.execute(select(c.id, c.event_id, c.occurred_at).where(*mine, c.event == row["event"])).first()
        at = row["occurred_at"]
        if same is not None and (same.event_id == row["event_id"] or same.occurred_at > at):
            return
        newest = db.execute(
            select(c.occurred_at, c.state).where(*mine).order_by(c.occurred_at.desc(), c.id.desc()).limit(1)
        ).first()
        drawn = self._machines.get(row["machine"])
        table = None if drawn is None else Transitions(drawn)
        state = None if table is None else _after(table, (newest and newest.state) or table.initial, row["event"], None)
        stamp = {
            "task_uuid": task_uuid.of(task),
            "state": state,
            "machine_version": recorded_version(db, row["machine"]),
        }
        values = row | stamp
        if same is None:
            db.execute(sqlite.insert(_latest_events).values(values))
        else:
            db.execute(update(_latest_events).where(c.id == same.id).values(values))
        daily_report.add(
            db,
            row["machine"],
            at,
            (newest and newest.state) or "",
            state or "",
            0.0 if newest is None else at - newest.occurred_at,
        )

    def latest_events(self, key: str) -> list[dict]:
        """`{machine, event, actor, at, state}` for each event name the task, or the run with that id, last took on a machine
        that keeps no history, oldest first."""
        c = _latest_events.c
        query = (
            select(c.machine, c.event, c.actor, c.occurred_at.label("at"), c.state)
            .where(or_(c.task_uuid == task_uuid.of(key), c.run == key))
            .order_by(c.occurred_at, c.id)
        )
        with self.engine.connect() as db:
            return [dict(row._mapping) for row in db.execute(query)]

    def _entered(self, db: Connection, task: str | None, row: dict) -> tuple[str | None, tuple[float, str] | None]:
        """The state the event leaves its task or run in on the machine the recorder draws, placed from the state
        its last stored row left it in (a row recorded before states were kept is placed on the machine), None for a
        machine the recorder does not draw; and that last row's time and state, None when it has none."""
        machine = self._machines.get(row["machine"])
        key = task or row["run"]
        if key is None:
            return None, None
        c = _machine_events.c
        params = {"key": key, "machine": row["machine"]}
        newest = db.execute(_NEWEST, params).first()
        newest = (newest[0], newest[2]) if newest else None
        if machine is None:
            return None, (newest[0], newest[1] or "") if newest else None
        if newest is None:
            return _after(Transitions(machine), Transitions(machine).initial, row["event"], None), None
        if newest[1] is None:  # a row recorded before states were kept: place the path from its start
            mine = (or_(c.task_uuid == task_uuid.of(key), c.run == key), c.machine == row["machine"])
            rows = db.execute(select(c.occurred_at, c.event, c.state).where(*mine).order_by(*_STEP_ORDER)).all()
            path, _ = machine_steps(machine, [tuple(r) for r in rows])
            before, last = path[-1]["state"], (path[-1]["at"], path[-1]["state"])
        else:
            before, last = newest[1], (newest[0], newest[1])
        return _after(Transitions(machine), before, row["event"], None), last

    def record_lane(
        self,
        event_id: str,
        task: str,
        status: str,
        at: float,
        *,
        cursor: int | None = None,
        event: Mapping[str, Any] | None = None,
        actor: str | None = None,
        connection: Connection | None = None,
    ) -> bool:
        """Write a task's lane change; True when a row was written. The status is kept as
        its lane id (`In Progress` is `in_progress`). One that repeats the task's last (a reconcile) is no change, and
        neither is an event id or a move (task, lane, time) the store already holds: a second writer adds no row.

        A source's change (`<source>/<id>`) repeats only the last status of the same source's task: two sources may
        key a task alike. `cursor`, the entry's id in the log, is saved in the same transaction, as is the lane `event`
        (the `board:lanes` fields, under `event_id`) a change writes: both land or neither does. The row keeps the `actor`
        that made the change, else the `event`'s. With `connection`, all of it joins the caller's transaction.
        """
        with nullcontext(connection) if connection is not None else self.engine.begin() as db:
            written = self._fold_lane(db, event_id, task, status, at, actor or (event or {}).get("actor"))
            if written and event is not None:
                insert_event(db, lane_events.STREAM, event, event_id)
            if cursor is not None:
                self.checkpoints.save(lane_events.STREAM, cursor, conn=db)
        return written

    def _fold_lane(
        self, db: Connection, event_id: str, task: str, status: str, at: float, actor: str | None = None
    ) -> bool:
        status = lane_id(status)
        name, slash, _ = event_id.partition("/")
        source = name if slash and name else None
        previous = _last_lane(db, task, source)
        last = None if previous is None else previous[0]
        if (last is not None and lane_id(last) == status) or _holds_move(db, task, source, status, at):
            return False
        change = self._insert(_lane_changes).values(
            event_id=event_id,
            task_uuid=task_uuid.of(task),
            old_status=last,
            new_status=status,
            observed_at=at,
            actor=actor,
            machine_version=recorded_version(db, TASK_MACHINE),
        )
        if db.execute(change.on_conflict_do_nothing().returning(_lane_changes.c.id)).first() is None:
            return False
        seconds = 0.0 if previous is None else at - previous[1]
        daily_report.add(db, _BOARD_FLOW, at, "" if last is None else lane_id(last), status, seconds)
        stays.enter(
            db, task, _BOARD_FLOW, status, at, None if previous is None else (previous[1], lane_id(previous[0]))
        )
        return True

    def import_lanes(self, changes: Iterable[Change]) -> int:
        """Add the lane changes of an earlier history, each once: how many of them the store holds that it did not.

        A change is written as the board's own event id names it, so one the store holds is not written again, and a
        move the store holds under another id (task, lane, time) or a change into the lane its task was already in
        adds nothing. Changes may be older than the rows the store holds, so the touched tasks are chained again.
        """
        ordered = sorted(changes, key=lambda change: change.at)
        ids = [change.event_id for change in ordered]
        last: dict[tuple[str, str], str] = {}
        with self.engine.begin() as db:
            held = _held_ids(db, ids)
            for event_id, task, lane, at in ordered:
                status = lane_id(lane)
                name, slash, _ = event_id.partition("/")
                source = name if slash else ""
                if last.get((source, task)) == status:
                    continue
                last[source, task] = status
                if _holds_move(db, task, name if slash and name else None, status, at):
                    continue
                row = {
                    "event_id": event_id,
                    "task_uuid": task_uuid.of(task),
                    "old_status": None,
                    "new_status": status,
                    "observed_at": at,
                }
                db.execute(self._insert(_lane_changes).values(row).on_conflict_do_nothing())
            _rechain(db, {task for _, task in last})
        with self.engine.connect() as db:
            return len(_held_ids(db, ids) - held)

    def daily_report(
        self, machine: str, since: str, until: str, *, state: str | None = None, bucket: str = "range"
    ) -> list[dict]:
        """`machine`'s counted moves and their seconds from local day `since` to `until` (ISO dates, inclusive),
        summed per `bucket`: `day`, `month`, `year` or one `range`; with a `state`, only the moves out of it. A bucket
        with no moves is absent. An indexed read of the daily rows that touches no event table."""
        with self.engine.connect() as db:
            return daily_report.read(db, machine, since, until, state=state, bucket=bucket)

    def record_step(self, workflow: str, step: str, depends: list[str] | None) -> None:
        """Remember a step of a pushed workflow; `depends` None keeps the dependencies already known."""
        insert = self._insert(_learned_steps).values(
            workflow=workflow, step=step, depends=json.dumps([] if depends is None else depends)
        )
        keys = ["workflow", "step"]
        with self.engine.begin() as db:
            if depends is None:
                db.execute(insert.on_conflict_do_nothing())
            else:
                db.execute(insert.on_conflict_do_update(index_elements=keys, set_={"depends": insert.excluded.depends}))

    def forget_workflow(self, workflow: str) -> None:
        """Drop the steps learned for a pushed workflow."""
        with self.engine.begin() as db:
            db.execute(_learned_steps.delete().where(_learned_steps.c.workflow == workflow))

    def learned_graphs(self) -> dict[str, dict[str, list[str]]]:
        """Each pushed workflow's steps, in the order they were first reported, with the steps each waits on."""
        steps = _learned_steps.c
        with self.engine.connect() as db:
            rows = db.execute(select(steps.workflow, steps.step, steps.depends).order_by(steps.id)).all()
        graphs: dict[str, dict[str, list[str]]] = {}
        for workflow, step, depends in rows:
            graphs.setdefault(workflow, {})[step] = json.loads(depends)
        return graphs

    def lane_rows(self, since: float | None = None) -> list[tuple[str, float, str | None, str]]:
        """`(task, at, from, to)` for every lane change of every task at or after epoch `since` (None: all), oldest
        first."""
        c = _lane_changes.c
        query = select(task_uuid.key_of(c.task_uuid), c.observed_at, c.old_status, c.new_status).order_by(*_LANE_ORDER)
        if since is not None:
            query = query.where(c.observed_at >= since)
        with self.engine.connect() as db:
            rows = db.execute(query).all()
        return [tuple(row) for row in rows]

    def machine_event_rows(self, since: float | None = None) -> list[tuple[str, str, float, str]]:
        """`(machine, key, at, event)` for every machine event at or after epoch `since` (None: all), oldest first; the key is
        the task, or the run when the event moved one."""
        c = _machine_events.c
        query = select(c.machine, func.coalesce(task_uuid.key_of(c.task_uuid), c.run), c.occurred_at, c.event).order_by(
            *_STEP_ORDER
        )
        if since is not None:
            query = query.where(c.occurred_at >= since)
        return self._read(query)

    def lane_changes(self) -> list[tuple[str, str, str, float]]:
        """`(event_id, task, lane, at)` for every lane change of every task, oldest first."""
        c = _lane_changes.c
        return self._read(
            select(c.event_id, task_uuid.key_of(c.task_uuid), c.new_status, c.observed_at).order_by(*_LANE_ORDER)
        )

    def _read(self, query):
        with self.engine.connect() as db:
            return [tuple(row) for row in db.execute(query).all()]

    def lane_path(self, task: str) -> list[dict]:
        """`{at, from, to}` for each time the task changed lane, oldest first; a task never seen has none."""
        return self.lane_paths([task])[task]

    def lane_paths(self, tasks: Iterable[str]) -> dict[str, list[dict]]:
        """Each task's `lane_path`, read for all of them in two statements: the UUID each key names, then their lane changes."""
        c, keys = _lane_changes.c, list(dict.fromkeys(tasks))
        if not keys:
            return {}
        paths: dict[str, list[tuple]] = {task: [] for task in keys}
        with self.engine.connect() as db:
            uuids = dict(zip(db.execute(select(*(task_uuid.of(task) for task in keys))).one(), keys, strict=True))
            rows = db.execute(
                select(c.task_uuid, c.observed_at, c.old_status, c.new_status, c.actor)
                .where(c.task_uuid.in_(uuids))
                .order_by(*_LANE_ORDER)
            ).all()
        for uuid, *row in rows:
            paths[uuids[uuid]].append(tuple(row))
        return {task: lane_changes(found) for task, found in paths.items()}

    def stays(self, tasks: Iterable[str], machine: str | None = None) -> dict[str, list[dict]]:
        """Each task's Stays on `machine`, or on every machine for None, oldest first, from their stored rows alone."""
        return task_stays(self.engine, tasks, machine)

    def traces(self, task: str) -> list[dict]:
        """The task's Traces, oldest first, from their stored rows alone."""
        return task_traces(self.engine, task)

    def creation(self, task: str) -> dict | None:
        """`{at, by}` of the task's `TaskCreated` Event, `by` the session its `created_by` names, else the Event's
        actor; None for a task whose History holds none, as an imported one."""
        if (event := EventStore(self.engine).first("task", task, "TaskCreated")) is None:
            return None
        session = fold.apply(None, event, strict=False)["created_by"]
        return {"at": event.at, "by": session or event.actor}

    def plan_revisions(self, task: str) -> int:
        """How many `PlanRevised` Events the task's History holds: plans rewritten after work began."""
        return EventStore(self.engine).count("task", task, "PlanRevised")

    def sessions(self, tasks: Iterable[str]) -> dict[str, list[dict]]:
        """Each task's `{session, pinned_at}` for each session a `Claimed` Event pinned to it, once, at its first pin,
        oldest first."""
        found: dict[str, list[dict]] = {}
        for task, claimed in EventStore(self.engine).read_type("task", list(tasks), "Claimed").items():
            pins: dict[str, float] = {}
            for event in claimed:
                pins.setdefault(event.payload["assignee"], event.at)
            found[task] = [{"session": session, "pinned_at": at} for session, at in pins.items()]
        return found

    def machine_path(self, task: str, flow: str) -> tuple[list[dict], int]:
        """The events of the task, or of the run with that id, on `flow` as `{at, event, state}` in order, and their count."""
        c = _machine_events.c
        with self.engine.connect() as db:
            rows = db.execute(
                select(c.occurred_at, c.event, c.state)
                .where(or_(c.task_uuid == task_uuid.of(task), c.run == task), c.machine == flow)
                .order_by(*_STEP_ORDER)
            ).all()
        return machine_steps(self._machines[flow], [tuple(row) for row in rows])

    def trajectory(self, task: str) -> list[dict]:
        """The task's points, oldest first, as `{at, machine, event, state, version}`: each machine event on a drawn
        machine, and each lane the task entered (machine `board`, no event), with the state and machine version stored
        when it was recorded. A row recorded before they were kept is placed on the drawn machine, and has no version."""
        uuid = task_uuid.of(task)
        m, lane = _machine_events.c, _lane_changes.c
        with self.engine.connect() as db:
            moves = db.execute(
                select(m.machine, m.occurred_at, m.event, m.state, m.machine_version)
                .where(m.task_uuid == uuid)
                .order_by(*_STEP_ORDER)
            ).all()
            lanes = db.execute(
                select(lane.observed_at, lane.new_status, lane.machine_version)
                .where(lane.task_uuid == uuid)
                .order_by(*_LANE_ORDER)
            ).all()
        tables = {
            name: Transitions(machine) for name, machine in self._machines.items() if name in {r[0] for r in moves}
        }
        states = {name: table.initial for name, table in tables.items()}
        points = []
        for machine, at, event, stored, version in moves:
            if machine in tables:
                states[machine] = _after(tables[machine], states[machine], event, stored)
            points.append(
                {"at": at, "machine": machine, "event": event, "state": states.get(machine, stored), "version": version}
            )
        points += [
            {"at": at, "machine": _BOARD_FLOW, "event": None, "state": state, "version": version}
            for at, state, version in lanes
        ]
        return sorted(points, key=lambda point: point["at"])

    def machine_states(self, task: str) -> list[dict]:
        """Where the task stands now on each machine it took an event on, in the order it first did, as `{machine,
        state, since}`: `since` is when it entered that state, which an event that keeps it leaves; on a machine that keeps
        no history it is the time of its newest event."""
        now: dict[str, dict] = {}
        for point in self.trajectory(task):
            machine, state = point["machine"], point["state"]
            if machine != _BOARD_FLOW and now.get(machine, {}).get("state") != state:
                now[machine] = {"machine": machine, "state": state, "since": point["at"]}
        for event in self.latest_events(task):  # a machine that keeps no history stands where its newest event left it
            if event["state"] is not None:
                now[event["machine"]] = {"machine": event["machine"], "state": event["state"], "since": event["at"]}
        return list(now.values())

    def task_events(self, task: str, since: float, now: float) -> list[dict]:
        """The task's events on every machine since epoch `since`, oldest first, as `{at, machine, event, from, to}`.

        Each machine's states are placed from the oldest event kept, so an event's `from` is where the task stood
        before it even when that came before `since`. Events older than the retention before `now` are not read.
        """
        c = _machine_events.c
        floor = since if self._retention is None else max(since, now - self._retention)
        query = (
            select(c.machine, c.occurred_at, c.event, c.state)
            .where(c.task_uuid == task_uuid.of(task), c.machine.in_(self._machines))
            .order_by(*_STEP_ORDER)
        )
        if self._retention is not None:
            query = query.where(c.occurred_at >= now - self._retention)
        with self.engine.connect() as db:
            rows = db.execute(query).all()
        tables = {machine: Transitions(self._machines[machine]) for machine in {row[0] for row in rows}}
        states = {machine: table.initial for machine, table in tables.items()}
        events = []
        for machine, at, event, stored in rows:
            before = states[machine]
            states[machine] = _after(tables[machine], before, event, stored)
            if at >= floor:
                events.append({"at": at, "machine": machine, "event": event, "from": before, "to": states[machine]})
        return events


def record_machine_events(store: HistoryStore, log: EventLog, stop: StopEvent) -> None:
    """Copy the log's machine events into `store` until `stop`, resuming after the cursor the store holds.

    A store with no cursor replays what the log retains. Entries read together are written with their cursor in one
    transaction (one at a time when one of them cannot be written), so a restart neither skips nor repeats one, and
    rows pruned unread are a gap (`Tail`). A database that cannot be reached is the sink down, not the entry bad, so
    the entry is read again on the next poll.
    """
    while not stop.is_set():
        try:
            after = store.checkpoints.load(machine_events.STREAM)[0]
            break
        except OperationalError as exc:
            logger.warning(
                "history: cannot read the %s cursor, retrying in %ss: %s", machine_events.STREAM, RETRY_DELAY, exc
            )
            # adr-exempt: retry
            stop.wait(RETRY_DELAY)
    else:
        return
    log.tail(machine_events.STREAM, after=after, batch=_RECORD_BATCH).run(
        lambda entry: store.record_machine(entry.event_id, entry.fields, cursor=entry.id),
        stop,
        transient=(OperationalError,),
        together=store.record_machines,
    )
