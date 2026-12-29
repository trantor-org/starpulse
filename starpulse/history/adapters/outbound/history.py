"""StarPulse's history store: a task's paths, kept past the streams' trim, in a SQLite database.

`database_url` in the config names the SQLite database; without one it is a file beside the config.
StarPulse owns these tables and creates them on first use.

Each `machine:events` entry (task- or run-keyed) is written here by the transaction that appends it to the event
log (`write_machine`), and a board adapter that reads a stream may record each lane change it reads, as a
`machine_events` row of the `board` machine.
The task's reads take the paths back from here.
"""

import json
import logging
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import nullcontext
from datetime import datetime
from functools import partial
from typing import Any

import _starpulse_history
from sqlalchemy import (
    Alias,
    ColumnElement,
    Connection,
    Engine,
    Table,
    bindparam,
    func,
    select,
    tuple_,
)
from sqlalchemy import event as sa_event

from starpulse.contracts.requests.filters import Term
from starpulse.event_log.database.migrate import require_migrated
from starpulse.event_log.log import events as machine_events
from starpulse.event_log.log.event_log import WAL_SIZE_LIMIT, queue_event, store_engine
from starpulse.event_log.log.lane_import import Change
from starpulse.event_log.machines import held as held_reads
from starpulse.event_log.machines import machine_refs
from starpulse.event_log.readmodel import rows, task_uuid
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.schema.tables import (
    BOARD_MACHINE,
    STATE_ONLY_MACHINES,
    epoch,
)
from starpulse.event_log.schema.tables import machine_events as _machine_events
from starpulse.event_log.store.machine_registry import TASK_MACHINE
from starpulse.event_log.store.state_rows import state_index
from starpulse.event_log.writer import client as writer_client
from starpulse.event_log.writer.upkeep import DeclareMachines
from starpulse.event_log.writer.writes import RecordLane
from starpulse.history.adapters.outbound import machine_moves, trajectory_rows
from starpulse.history.adapters.outbound.completed_spend import (
    Place,
    completed_spend,
    finished_spend,
)
from starpulse.history.adapters.outbound.stays import (
    keep_state_times,
)
from starpulse.history.application.queries.stays import of_tasks as task_stays
from starpulse.history.model.spend import delivery_progress, time_in_phases, waited_before_start, worked_at_finish
from starpulse.machine_engine.model.transitions import Table as Transitions

__all__ = ["HistoryStore", "machine_row", "machine_steps"]

logger = logging.getLogger(__name__)

#: How long a write waits on another process's write lock, in seconds. Every worker opens the store at `serve` start,
#: and one migrating a large history holds the lock for seconds.
_SQLITE_BUSY_TIMEOUT = 60.0
#: How many event ids one statement asks the lane history for, under SQLite's limit on bound parameters.
_TASKS_PER_QUERY = 500
#: A path's order: by time, and the earlier insert first when two rows share one.
_STEP_ORDER = (_machine_events.c.occurred_on, _machine_events.c.seq)
_LANE = _machine_events.c.machine_id == machine_refs.id_of(BOARD_MACHINE)


def _source(event_id: ColumnElement) -> ColumnElement:
    """The source a lane row's `<source>/<id>` event id names, empty for a board's own."""
    return func.substr(event_id, 1, func.instr(event_id, "/") - 1)


def _left(row: Alias | Table) -> ColumnElement:
    """The lane the task stood in before `row`'s move: the state of its newest earlier lane row of the same source."""
    p = _machine_events.alias("earlier")
    return (
        select(machine_refs.key_of(p.c.state_id))
        .where(
            p.c.machine_id == machine_refs.id_of(BOARD_MACHINE),
            p.c.task_id == row.c.task_id,
            _source(p.c.event_id) == _source(row.c.event_id),
            tuple_(p.c.occurred_on, p.c.seq) < tuple_(row.c.occurred_on, row.c.seq),
        )
        .order_by(p.c.occurred_on.desc(), p.c.seq.desc())
        .limit(1)
        .scalar_subquery()
    )


#: Every lane change of the tasks `uuids` names, with the lane each came from: built once, since building it per call cost more than running it.
_LANE_PATHS = (
    select(
        _machine_events.c.task_id,
        epoch(_machine_events.c.occurred_on),
        _left(_machine_events),
        machine_refs.key_of(_machine_events.c.state_id),
        _machine_events.c.actor,
    )
    .where(_LANE, _machine_events.c.task_id.in_(bindparam("uuids", expanding=True)))
    .order_by(*_STEP_ORDER)
)

#: The time, state and machine version of each lane the task named `task` entered: built once, like `_LANE_PATHS`.
_LANE_POINTS = (
    select(
        epoch(_machine_events.c.occurred_on),
        machine_refs.key_of(_machine_events.c.state_id),
        machine_refs.hash_of(_machine_events.c.machine_version_id),
    )
    .where(_LANE, _machine_events.c.task_id == task_uuid.of(bindparam("task")))
    .order_by(*_STEP_ORDER)
)


def _held_ids(db: Connection, event_ids: list[str]) -> set[str]:
    """The `event_ids` machine events hold: an id is unique across machines, so no lane filter narrows it (one made
    SQLite walk every board row by the machine index for each batch)."""
    c = _machine_events.c
    held: set[str] = set()
    for start in range(0, len(event_ids), _TASKS_PER_QUERY):
        held.update(
            db.execute(select(c.event_id).where(c.event_id.in_(event_ids[start : start + _TASKS_PER_QUERY]))).scalars()
        )
    return held


def _creation(made: Mapping[str, Any] | None) -> dict | None:
    return None if made is None else {"at": made["created_on"], "by": made["created_by"] or ""}


def _lane_hops(rows: list[tuple[float, str | None, str, str | None]]) -> list[dict]:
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

    Each event is placed by the rule the machine level uses (`domain.transitions.Table.target`): one the machine does not
    declare from the task's state leaves the task where it was. A row is never dropped, so the count is the row count. A row may carry a third item, the state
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
        "occurred_on": float(fields["time"]),
        "sha": (fields.get("data") or {}).get("sha"),
    }


class _Caller:
    """What the History crate (`history/verdicts`) asks of one connection: its statements run here, in the caller's
    transaction."""

    def __init__(self, db: Connection, machines: Mapping[str, dict]) -> None:
        self._db = db
        self._machines = machines

    def rows(self, sql: str, params: tuple[str | None, ...]) -> list[tuple]:
        return [tuple(row) for row in self._db.exec_driver_sql(sql, params)]

    def execute(self, sql: str, params: tuple[str | None, ...]) -> int:
        return self._db.exec_driver_sql(sql, params).rowcount

    def machine_id(self, name: str) -> str:
        return machine_refs.machine_id(self._db, name)

    def declare(self, machine: str, state: str) -> None:
        machine_refs.declare(self._db, machine, [state])

    def queue(self, stream: str, event_id: str, fields: str) -> None:
        queue_event(self._db, stream, json.loads(fields), event_id)

    def drawn(self, name: str) -> Transitions | None:
        machine = self._machines.get(name)
        return None if machine is None else Transitions(machine)

    def warn(self, message: str) -> None:
        logger.warning("history: %s", message)


def _sqlite_tune(dbapi_connection: Any, _record: Any) -> None:
    """Bound the -wal file, skip the per-commit -wal fsync and refresh the planner statistics, as each pooled connection opens.

    The server exits without disposing its pool, so a connection-close hook never runs; opening is when SQLite's own
    guidance runs `optimize`, and 0x10000 makes it look at every table, not only those this connection has touched.
    """
    dbapi_connection.execute(f"PRAGMA journal_size_limit={WAL_SIZE_LIMIT}")
    dbapi_connection.execute("PRAGMA synchronous=NORMAL")
    if not dbapi_connection.execute("PRAGMA query_only").fetchone()[0]:  # the writer refreshes them for a worker
        dbapi_connection.execute("PRAGMA optimize=0x10002")


class HistoryStore:
    """The history in one database; consumer threads write and request threads read, each through its own connection.

    `machines` are the machines the page draws, which place a task's events on its path. `check_standings` answers the checks verdict
    state and time of each pull request, (repository, number), a forge adapter holds one of; without it none has.
    """

    def __init__(
        self,
        url: str,
        machines: Mapping[str, dict],
        engine: Engine | None = None,
        check_standings: Callable[[Engine, tuple], dict[tuple[str, int], tuple[str, float]]] = lambda _engine, _prs: {},
    ) -> None:
        self.engine = engine or store_engine(url, _SQLITE_BUSY_TIMEOUT)
        sa_event.listen(self.engine, "connect", _sqlite_tune)
        self._machines = machines
        self._check_standings = check_standings
        require_migrated(self.engine)
        # a machine drawn here has a row, and its states, for the history that names them
        drawn_states = {name: [state["id"] for state in drawn["states"]] for name, drawn in machines.items()}
        writer_client.write(self.engine, DeclareMachines(machines=drawn_states))
        held_reads.drop(self.engine)
        self._board = ReadModel(self.engine)

    def record_machine(self, entry_id: str, fields: Mapping[str, Any]) -> None:
        """Write one machine event in its own transaction."""
        with self.engine.begin() as db:
            self.write_machine(db, entry_id, dict(fields))

    def write_machine(self, db: Connection, entry_id: str, fields: dict) -> None:
        """Keep the event's history, through the History crate. A state-only machine's edge and move count are read
        here, since the crate asks the store for neither."""
        edge, count = self.state_only(fields)
        _starpulse_history.record(_Caller(db, self._machines), entry_id, json.dumps(fields), edge)
        count()

    def state_only(self, fields: Mapping[str, Any]) -> tuple[tuple[str, str] | None, Callable[[], None]]:
        """What the History crate cannot read of a state-only machine's event: the edge it takes, and what counts its
        move once it is queued. No edge, and nothing to count, for any other event."""
        row = machine_row("", fields)
        key = fields.get("task") or row["run"]
        if (
            row["machine"] not in STATE_ONLY_MACHINES
            or key is None
            or row["occurred_on"] < machine_events.EARLIEST_TIME
        ):
            return None, lambda: None
        before, since = self._standing(row["machine"], key, fields.get("data"))
        edge, state = None, ""
        if (drawn := self._machines.get(row["machine"])) is not None:
            table = Transitions(drawn)
            source = before or table.initial
            target = table.target(source, row["event"])
            edge = None if target is None else (source, target)
            state = target or source
        count = partial(
            machine_moves.add,
            row["machine"],
            before or "",
            state,
            0.0 if since is None else row["occurred_on"] - since,
        )
        return edge, count

    def _standing(self, machine: str, key: str, data: Mapping[str, Any] | None) -> tuple[str | None, float | None]:
        """The state `key` stands in on a state-only `machine` and since when: a harness task's or session's row in
        `machine_tasks`, a pull request's checks verdict as `check_standings` answers it (named by the event's data), else None."""
        if machine == "pr-checks":
            repository, number = (data or {}).get("repository"), (data or {}).get("pr")
            standing = self._check_standings(self.engine, ((repository, number),)) if repository and number else {}
            return next(iter(standing.values()), (None, None))
        agent = self._board.machine_task(machine, key)
        return (None, None) if agent is None else (agent["state"], agent["active"])

    def record_lane(
        self,
        event_id: str,
        task: str,
        status: str,
        at: float,
        *,
        event: Mapping[str, Any] | None = None,
        actor: str | None = None,
        connection: Connection | None = None,
    ) -> bool:
        """Write a task's lane change; True when a row was written. The status is kept as
        its lane id (`In Progress` is `in_progress`). One that repeats the task's last (a reconcile) is no change, and
        neither is an event id or a move (task, lane, time) the store already holds: a second writer adds no row.

        A source's change (`<source>/<id>`) repeats only the last status of the same source's task: two sources may
        key a task alike. The lane `event` (the `board:lanes` fields, under `event_id`) a change writes is saved in the
        same transaction: both land or neither does. The row keeps the `actor` that made the change, else the `event`'s.
        With `connection`, all of it joins the caller's transaction; without one the store's writer makes it, where
        this process routes to it.
        """
        if connection is None and writer_client.routes(self.engine.url.database):
            with self.engine.connect() as db:
                status_key = state_index(db, TASK_MACHINE).key_of(status) or status
            change = RecordLane(
                event_id=event_id,
                task=task,
                status=status_key,
                at=at,
                actor=actor or (event or {}).get("actor"),
                event=None if event is None else dict(event),
            )
            if (written := writer_client.send(self.engine.url.database, change)) is not None:
                held_reads.drop(self.engine)
                return written
        with nullcontext(connection) if connection is not None else self.engine.begin() as db:
            states = state_index(db, TASK_MACHINE)
            return _starpulse_history.lane(
                _Caller(db, self._machines),
                event_id,
                task,
                states.key_of(status) or status,
                at,
                actor or (event or {}).get("actor"),
                None if event is None else json.dumps(dict(event)),
            )

    def import_lanes(self, changes: Iterable[Change]) -> int:
        """Add the lane changes of an earlier history, each once: how many of them the store holds that it did not.

        A change is written as the board's own event id names it, so one the store holds is not written again, and a
        move the store holds under another id (task, lane, time) or a change into the lane its task was already in
        adds nothing. Each is a `board` machine event, and the lane a task left is read from the row before it. A task
        that gained one has its `state_times` totalled again from its events.
        """
        ordered = sorted(changes, key=lambda change: change.at)
        ids = [change.event_id for change in ordered]
        last: dict[tuple[str, str], str] = {}
        gained: set[str] = set()
        with self.engine.begin() as db:
            states = state_index(db, TASK_MACHINE)
            held = _held_ids(db, ids)
            for event_id, task, lane, at in ordered:
                status = states.key_of(lane) or lane
                name, slash, _ = event_id.partition("/")
                source = name if slash else ""
                if last.get((source, task)) == status or not task_uuid.held(
                    db, task
                ):  # a task no row holds has no lane
                    continue
                last[source, task] = status
                if _starpulse_history.add_lane(_Caller(db, self._machines), event_id, task, status, at, None):
                    gained.add(task)
            keep_state_times(db, gained, BOARD_MACHINE)
        with self.engine.connect() as db:
            return len(_held_ids(db, ids) - held)

    def lane_rows(self) -> list[tuple[str, float, str | None, str]]:
        """`(task, at, from, to)` for every lane change of every task, oldest first."""
        c = _machine_events.c
        query = (
            select(
                task_uuid.key_of(c.task_id),
                epoch(c.occurred_on),
                _left(_machine_events),
                machine_refs.key_of(c.state_id),
            )
            .where(_LANE)
            .order_by(*_STEP_ORDER)
        )
        with self.engine.connect() as db:
            rows = db.execute(query).all()
        return [tuple(row) for row in rows]

    def lane_path(self, task: str) -> list[dict]:
        """`{at, from, to}` for each time the task changed lane, oldest first; a task never seen has none."""
        return self.lane_paths([task])[task]

    def lane_paths(self, tasks: Iterable[str]) -> dict[str, list[dict]]:
        """Each task's `lane_path`, read for all of them in two statements: the UUID each key names, then their lane changes."""
        keys = list(dict.fromkeys(tasks))
        if not keys:
            return {}
        paths: dict[str, list[tuple]] = {task: [] for task in keys}
        with self.engine.connect() as db:
            uuids = dict(zip(db.execute(select(*(task_uuid.of(task) for task in keys))).one(), keys, strict=True))
            rows = db.execute(_LANE_PATHS, {"uuids": list(uuids)}).all()
        for uuid, *row in rows:
            paths[uuids[uuid]].append(tuple(row))
        return {task: _lane_hops(found) for task, found in paths.items()}

    def stays(self, tasks: Iterable[str], machine: str | None = None) -> dict[str, list[dict]]:
        """Each task's Stays on `machine`, or on every machine for None, oldest first, from their stored rows alone."""
        return task_stays(self.engine, tasks, machine)

    def completed_spend(
        self, groups: Sequence[Sequence[Term]], after: Place | None, limit: int
    ) -> tuple[list[dict], int]:
        """A page of what completed tasks spent per model and effort (`completed_spend.completed_spend`)."""
        return completed_spend(self.engine, groups, after, limit)

    def finished_spend(
        self, groups: Sequence[Sequence[Term]], after: tuple[datetime, str] | None, limit: int
    ) -> tuple[list[dict], int]:
        """A page of the completed tasks' settled figures (`completed_spend.finished_spend`)."""
        return finished_spend(self.engine, groups, after, limit)

    def phase_time(
        self,
        task: str,
        at: float,
        machine: str,
        working: str,
        done: str,
        quiet: Iterable[tuple[float, float]] | None = None,
    ) -> (
        tuple[dict[str, str], dict[str, float], dict[str, float] | None, dict[tuple[str, str], float], dict[str, float]]
        | None
    ):
        """The seconds per phase of the work that reached `done` at `at`, the silent ones of each, its seconds per
        (phase, step) and per qa lens (`spend.time_in_phases`), under the task's `kind`, `size`, `effort` and `model` labels, each
        `unknown` when unrecorded; None for no time in `working`."""
        held = task_stays(self.engine, [task], live=True)[task]
        with self.engine.connect() as db:
            reviews = [(row.at, row.event) for row in trajectory_rows.of_task(db, task, "qa")]
        seconds, silent, stepped, lenses, model = time_in_phases(held, machine, working, done, at, quiet, reviews)
        if not seconds:
            return None
        names = ("kind", "size", "effort")
        facts = self._facts([task], *names).get(task, {})
        labels = {name: str(facts.get(name) or "unknown") for name in names}
        return labels | {"model": model or "unknown"}, seconds, silent, stepped, lenses

    def delivery_progress(
        self, task: str, at: float, machines: Collection[str], working: str, review: str, done: str
    ) -> tuple[str | None, set[tuple[str, str]]]:
        """The delivery step the task was in at its lane move at `at`, and the delivery states it has reached since its
        last `done` (`spend.delivery_progress`)."""
        return delivery_progress(self.trajectory(task), at, machines, working, review, done)

    def finish_time(
        self,
        task: str,
        at: float,
        working: str,
        ends: Collection[str | None],
        quiet: Iterable[tuple[float, float]] | None = None,
    ) -> tuple[str | None, object, float] | None:
        """The task's `kind`, `size` and seconds of work in `working`, when the move at `at` is the first to take it from
        there to a lane of `ends` (`spend.worked_at_finish`); None for any other move."""
        held = () if quiet is None else task_stays(self.engine, [task], "pull-request", live=True)[task]
        worked = worked_at_finish(self.lane_path(task), at, working, ends, held, quiet)
        if worked is None:
            return None
        facts = self._facts([task], "kind", "size").get(task, {})
        return facts.get("kind"), facts.get("size"), worked

    def start_time(self, task: str, at: float, working: str, waiting: str | None) -> tuple[bool, float] | None:
        """Whether the task waited in `waiting` on a task it depends on, and the seconds from its creation to the move at
        `at`, when that move is its first into `working`; None for any other move."""
        waited = waited_before_start(self.lane_path(task), at, working, waiting)
        if waited is None:
            return None
        with self.engine.connect() as db:
            made = rows.creation_facts(db, task)
            if made is None or made["created_on"] is None:
                return None
            return waited and rows.depends(db, task), at - made["created_on"].timestamp()

    def task_labels(self, task: str) -> Sequence[str]:
        """The task's labels; none for a task with no row."""
        return self._facts([task], "labels").get(task, {}).get("labels") or ()

    def creation(self, task: str) -> dict | None:
        """`{at, by}` of the task's creation, `by` the session its `created_by` names; None for a task with no row."""
        with self.engine.connect() as db:
            return _creation(rows.creation_facts(db, task))

    def sessions(self, tasks: Iterable[str]) -> dict[str, list[dict]]:
        """Each task's `{session, pinned_at}` for each session a claim pinned to it, once, at its first pin, oldest first."""
        asked = list(tasks)
        found = self._facts(asked, "pins")
        return {task: [dict(pin) for pin in found.get(task, {}).get("pins", [])] for task in asked}

    def _facts(self, tasks: Sequence[str], *names: str) -> dict[str, dict]:
        with self.engine.connect() as db:
            return rows.facts(db, tasks, *names)

    def trajectory(self, task: str) -> list[dict]:
        """The task's points, oldest first, as `{at, machine, event, state, version}`: each machine event on a drawn
        machine, from its stored point, and each lane the task entered (machine `board`, no event), with the state and
        machine version stored when it was recorded. A row recorded before they were kept is placed on the drawn machine, and has no version."""
        with self.engine.connect() as db:
            moves = trajectory_rows.of_task(db, task)
            lanes = db.execute(_LANE_POINTS, {"task": task}).all()
        tables = {
            name: Transitions(machine) for name, machine in self._machines.items() if name in {m.machine for m in moves}
        }
        states = {name: table.initial for name, table in tables.items()}
        points = []
        for at, machine, event, stored, version in moves:
            if machine in tables:
                states[machine] = _after(tables[machine], states[machine], event, stored)
            points.append(
                {"at": at, "machine": machine, "event": event, "state": states.get(machine, stored), "version": version}
            )
        points += [
            {"at": at, "machine": BOARD_MACHINE, "event": None, "state": state, "version": version}
            for at, state, version in lanes
        ]
        return sorted(points, key=lambda point: point["at"])

    def task_events(self, task: str, since: float) -> list[dict]:
        """The task's events on every drawn machine since epoch `since`, oldest first, as `{at, machine, event, from,
        to}`.

        Each machine's states are placed from the task's first point, so an event's `from` is where the task stood
        before it even when that came before `since`.
        """
        with self.engine.connect() as db:
            rows = [point for point in trajectory_rows.of_task(db, task) if point.machine in self._machines]
        tables = {machine: Transitions(self._machines[machine]) for machine in {point.machine for point in rows}}
        states = {machine: table.initial for machine, table in tables.items()}
        events = []
        for at, machine, event, stored, _ in rows:
            before = states[machine]
            states[machine] = _after(tables[machine], before, event, stored)
            if at >= since:
                events.append({"at": at, "machine": machine, "event": event, "from": before, "to": states[machine]})
        return events
