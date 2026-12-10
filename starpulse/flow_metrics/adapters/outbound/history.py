"""StarPulse's history store: a task's paths, kept past the streams' trim, in a SQLite database.

`database_url` in the config names the SQLite database; without one it is a file beside the config.
StarPulse owns these tables and creates them on first use.

Each `machine:events` entry (task- or run-keyed) is written here by the transaction that appends it to the event
log (`write_machine`), and a board adapter that reads a stream may record each lane change it reads, as a
`machine_events` row of the `board` machine.
`POST /graphql` reads the paths back through `lane_path` and `machine_path`.
"""

import logging
from collections.abc import Iterable, Mapping
from contextlib import nullcontext
from typing import Any

from sqlalchemy import (
    Alias,
    ColumnElement,
    Connection,
    Engine,
    Table,
    bindparam,
    func,
    or_,
    select,
    tuple_,
    union_all,
)
from sqlalchemy import event as sa_event
from sqlalchemy.dialects import sqlite

from starpulse.event_log import events as machine_events
from starpulse.event_log import lane_events
from starpulse.event_log.checkpoints import Checkpoints
from starpulse.event_log.event_log import WAL_SIZE_LIMIT, insert_event, store_engine
from starpulse.event_log.lane_import import Change
from starpulse.event_log.migrate import require_migrated
from starpulse.event_log.readmodel import fold, task_uuid
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.store import EventStore
from starpulse.event_log.store.machine_registry import TASK_MACHINE, recorded_version
from starpulse.event_log.store.state_rows import state_index
from starpulse.event_log.tables import BOARD_MACHINE, STATE_ONLY_MACHINES, pull_requests
from starpulse.event_log.tables import machine_events as _machine_events
from starpulse.flow_metrics.adapters.outbound import machine_moves, stays, trajectory_points
from starpulse.flow_metrics.adapters.outbound.stays import of_tasks as task_stays
from starpulse.flow_metrics.adapters.outbound.stays import stay_of
from starpulse.flow_metrics.adapters.outbound.stays import stored as stored_stays
from starpulse.machine_engine.model.transitions import Table as Transitions

__all__ = ["HistoryStore", "machine_row", "machine_steps"]

logger = logging.getLogger(__name__)

#: How long a write waits on another process's write lock, in seconds. Every worker opens the store at `serve` start,
#: and one migrating a large history holds the lock for seconds.
_SQLITE_BUSY_TIMEOUT = 60.0
#: How many event ids one statement asks the lane history for, under SQLite's limit on bound parameters.
_TASKS_PER_QUERY = 500
#: A path's order: by time, and the earlier insert first when two rows share one.
_STEP_ORDER = (_machine_events.c.occurred_at, _machine_events.c.id)
_LANE = _machine_events.c.machine == BOARD_MACHINE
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


def _source(event_id: ColumnElement) -> ColumnElement:
    """The source a lane row's `<source>/<id>` event id names, empty for a board's own."""
    return func.substr(event_id, 1, func.instr(event_id, "/") - 1)


def _left(row: Alias | Table) -> ColumnElement:
    """The lane the task stood in before `row`'s move: the state of its newest earlier lane row of the same source."""
    p = _machine_events.alias("earlier")
    return (
        select(p.c.state)
        .where(
            p.c.machine == BOARD_MACHINE,
            p.c.task_uuid == row.c.task_uuid,
            _source(p.c.event_id) == _source(row.c.event_id),
            tuple_(p.c.occurred_at, p.c.id) < tuple_(row.c.occurred_at, row.c.id),
        )
        .order_by(p.c.occurred_at.desc(), p.c.id.desc())
        .limit(1)
        .scalar_subquery()
    )


#: A task's last lane: its latest observation, the later insert on a tie.
def _last_lane(db: Connection, task: str, source_name: str | None) -> tuple[str, float] | None:
    """The status and time of the task's latest lane change; with a `source_name`, of the change that source sent."""
    c = _machine_events.c
    query = (
        select(c.state, c.occurred_at)
        .where(_LANE, c.task_uuid == task_uuid.of(task))
        .order_by(c.occurred_at.desc(), c.id.desc())
        .limit(1)
    )
    if source_name is not None:
        query = query.where(c.event_id.startswith(f"{source_name}/", autoescape=True))
    row = db.execute(query).first()
    return None if row is None else (row[0], row[1])


def _holds_move(db: Connection, task: str, source_name: str | None, status: str, at: float) -> bool:
    """Whether the history holds the task's move into `status` at `at`: a second writer of the move adds nothing."""
    c = _machine_events.c
    query = (
        select(c.id).where(_LANE, c.task_uuid == task_uuid.of(task), c.state == status, c.occurred_at == at).limit(1)
    )
    if source_name is not None:
        query = query.where(c.event_id.startswith(f"{source_name}/", autoescape=True))
    return db.execute(query).first() is not None


def _held_ids(db: Connection, event_ids: list[str]) -> set[str]:
    """The `event_ids` the lane history holds."""
    c = _machine_events.c
    held: set[str] = set()
    for start in range(0, len(event_ids), _TASKS_PER_QUERY):
        held.update(
            db.execute(
                select(c.event_id).where(_LANE, c.event_id.in_(event_ids[start : start + _TASKS_PER_QUERY]))
            ).scalars()
        )
    return held


def _lane_row(event_id: str, status: str, at: float, actor: str | None) -> dict[str, Any]:
    """The `board` machine event of a task entering lane `status` at `at`: it is the lane, and the event names it."""
    return {
        "event_id": event_id,
        "machine": BOARD_MACHINE,
        "event": f"to_{status}",
        "actor": actor,
        "occurred_at": at,
        "state": status,
    }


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


def _depth(fields: Mapping[str, Any]) -> int:
    """How many policy actions led to the machine event whose stream entry holds `fields`: 0 when none did."""
    return int((fields.get("data") or {}).get("depth") or 0)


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

    `machines` are the machines the page draws, which place a task's events on its path.
    """

    def __init__(self, url: str, machines: Mapping[str, dict], engine: Engine | None = None) -> None:
        self.engine = engine or store_engine(url, _SQLITE_BUSY_TIMEOUT)
        sa_event.listen(self.engine, "connect", _sqlite_tune)
        self._machines = machines
        require_migrated(self.engine)
        self._board = ReadModel(self.engine)

    def _insert(self, table: Table):
        return sqlite.insert(table)

    @property
    def checkpoints(self) -> Checkpoints:
        """How far each reader of the log got, so a restart resumes after the last entry it recorded."""
        return Checkpoints(self.engine)

    def record_machine(self, entry_id: str, fields: Mapping[str, Any]) -> None:
        """Write one machine event in its own transaction."""
        with self.engine.begin() as db:
            self.write_machine(db, entry_id, dict(fields))

    def write_machine(self, db: Connection, entry_id: str, fields: dict) -> None:
        task = fields.get("task")
        row = machine_row(entry_id, fields)
        if row["occurred_at"] < machine_events.EARLIEST_TIME:
            logger.warning(
                "history: machine event %s timed %s is before %s, not recorded",
                row["event_id"],
                row["occurred_at"],
                machine_events.EARLIEST_TIME,
            )
        elif row["machine"] in STATE_ONLY_MACHINES:
            self._count_move(db, task, row, fields)
        else:
            state, before = self._entered(db, task, row)
            version = recorded_version(db, row["machine"])
            stamp = {"task_uuid": _TASK_UUID, "state": state, "machine_version": version}
            insert = self._insert(_machine_events).values(row | stamp).on_conflict_do_nothing()
            written = db.execute(insert, {"task_key": task})
            if written.rowcount:
                self._moved(db, task, row, before and before[1], _depth(fields))
                at = row["occurred_at"]
                if task and task_uuid.held(db, task):  # the Trajectory and the Stays go with their task's row
                    trajectory_points.add(db, task, row["machine"], row["event"], state, version, at)
                    if state is not None:
                        stays.enter(db, task, row["machine"], state, at, before)

    def _count_move(self, db: Connection, task: str | None, row: dict, fields: Mapping[str, Any]) -> None:
        """Count the move the event takes, from the state its machine's row holds for the task or run (or its pull
        request): no row of the event is kept. The move's length runs from the row's last move."""
        key = task or row["run"]
        if key is None:
            return
        before, since = self._standing(row["machine"], key, fields.get("data"))
        drawn = self._machines.get(row["machine"])
        table = None if drawn is None else Transitions(drawn)
        state = None if table is None else _after(table, before or table.initial, row["event"], None)
        at = row["occurred_at"]
        self._moved(db, task, row, before, _depth(fields))
        machine_moves.add(db, row["machine"], before or "", state or "", 0.0 if since is None else at - since)

    def _standing(self, machine: str, key: str, data: Mapping[str, Any] | None) -> tuple[str | None, float | None]:
        """The state `key` stands in on a state-only `machine` and since when: a harness task's or session's row in
        `machine_tasks`, a pull request's rollup in `pull_requests` (named by the event's data), else None."""
        if machine == "pr-checks":
            repository, number = (data or {}).get("repository"), (data or {}).get("pr")
            standing = self._rollups((repository, number)) if repository and number else {}
            return next(iter(standing.values()), (None, None))
        agent = self._board.machine_task(machine, key)
        return (None, None) if agent is None else (agent["state"], agent["active"])

    def _rollups(self, *prs: tuple[str, int]) -> dict[tuple[str, int], tuple[str, float]]:
        """The rollup state and time of each of `prs`, (repository, number), that has one."""
        if not prs:
            return {}
        c = pull_requests.c
        query = select(c.repo, c.number, c.rollup).where(tuple_(c.repo, c.number).in_(prs))
        with self.engine.connect() as db:  # a row with no rollup holds JSON null, which SQL does not read as null
            return {(r.repo, r.number): (r.rollup["state"], r.rollup["at"]) for r in db.execute(query) if r.rollup}

    def _moved(self, db: Connection, task: str | None, row: dict, before: str | None, depth: int) -> None:
        """Put the edge the event took, on a machine history draws, on the log's moves stream, with the `depth` of policy
        actions that led to it."""
        if (drawn := self._machines.get(row["machine"])) is None:
            return
        table = Transitions(drawn)
        source = before or table.initial
        if (target := table.target(source, row["event"])) is None:
            return
        move = {"machine": row["machine"], "event": row["event"], "from": source, "to": target}
        named = {name: value for name, value in (("task", task), ("run", row["run"])) if value}
        led = {"depth": depth} if depth else {}
        insert_event(db, machine_events.MOVES_STREAM, move | named | led, f"move:{row['event_id']}")

    def _entered(self, db: Connection, task: str | None, row: dict) -> tuple[str | None, tuple[float, str] | None]:
        """The state the event leaves its task or run in on a machine history draws, placed from the state
        its last stored row left it in (a row recorded before states were kept is placed on the machine), None for a
        machine it does not draw; and that last row's time and state, None when it has none."""
        machine = self._machines.get(row["machine"])
        key = task or row["run"]
        if key is None:
            return None, None
        c = _machine_events.c
        params = {"key": key, "machine": row["machine"]}
        newest = db.execute(_NEWEST, params).first()
        newest = (newest[0], newest[2]) if newest else None
        # A Task whose rows were archived stands where its Trajectory's last point left it.
        points = trajectory_points.of_task(db, task, row["machine"]) if task and newest is None else []
        if points:
            newest = (points[-1].at, points[-1].state)
        if machine is None:
            return None, (newest[0], newest[1] or "") if newest else None
        if newest is None:
            return _after(Transitions(machine), Transitions(machine).initial, row["event"], None), None
        if newest[1] is None:  # a row recorded before states were kept: place the path from its start
            mine = (or_(c.task_uuid == task_uuid.of(key), c.run == key), c.machine == row["machine"])
            points = points or (trajectory_points.of_task(db, task, row["machine"]) if task else [])
            stored = db.execute(select(c.occurred_at, c.event, c.state).where(*mine).order_by(*_STEP_ORDER)).all()
            archived = [(point.at, point.event, point.state) for point in points]
            seen = {(at, event) for at, event, _ in archived}
            rows = archived + [tuple(r) for r in stored if (r[0], r[1]) not in seen]
            path, _ = machine_steps(machine, rows)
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
        if not task_uuid.held(db, task):  # a lane no row holds is the lane of no task
            return False
        states = state_index(db, TASK_MACHINE)
        status = states.key_of(status) or status
        name, slash, _ = event_id.partition("/")
        source = name if slash and name else None
        previous = _last_lane(db, task, source)
        last = None if previous is None else previous[0]
        left = None if last is None else states.key_of(last) or last
        if left == status or _holds_move(db, task, source, status, at):
            return False
        move = {
            **_lane_row(event_id, status, at, actor),
            "task_uuid": _TASK_UUID,
            "machine_version": recorded_version(db, TASK_MACHINE),
        }
        written = db.execute(self._insert(_machine_events).values(move).on_conflict_do_nothing(), {"task_key": task})
        if not written.rowcount:
            return False
        stays.enter(db, task, BOARD_MACHINE, status, at, None if previous is None else (previous[1], left or ""))
        return True

    def import_lanes(self, changes: Iterable[Change]) -> int:
        """Add the lane changes of an earlier history, each once: how many of them the store holds that it did not.

        A change is written as the board's own event id names it, so one the store holds is not written again, and a
        move the store holds under another id (task, lane, time) or a change into the lane its task was already in
        adds nothing. Each is a `board` machine event, and the lane a task left is read from the row before it.
        """
        ordered = sorted(changes, key=lambda change: change.at)
        ids = [change.event_id for change in ordered]
        last: dict[tuple[str, str], str] = {}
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
                if _holds_move(db, task, name if slash and name else None, status, at):
                    continue
                row = _lane_row(event_id, status, at, None) | {"task_uuid": _TASK_UUID}
                db.execute(self._insert(_machine_events).values(row).on_conflict_do_nothing(), {"task_key": task})
        with self.engine.connect() as db:
            return len(_held_ids(db, ids) - held)

    def lane_rows(self, since: float | None = None) -> list[tuple[str, float, str | None, str]]:
        """`(task, at, from, to)` for every lane change of every task at or after epoch `since` (None: all), oldest
        first."""
        c = _machine_events.c
        query = (
            select(task_uuid.key_of(c.task_uuid), c.occurred_at, _left(_machine_events), c.state)
            .where(_LANE)
            .order_by(*_STEP_ORDER)
        )
        if since is not None:
            query = query.where(c.occurred_at >= since)
        with self.engine.connect() as db:
            rows = db.execute(query).all()
        return [tuple(row) for row in rows]

    def machine_event_rows(self, since: float | None = None) -> list[tuple[str, str, float, str]]:
        """`(machine, key, at, event)` for every machine event at or after epoch `since` (None: all), oldest first; the key is
        the task, or the run when the event moved one. A Task's come from its Trajectory points, which outlast its rows,
        and a run's from its rows."""
        c = _machine_events.c
        runs = select(c.machine, c.run, c.occurred_at, c.event).where(c.task_uuid.is_(None)).order_by(*_STEP_ORDER)
        if since is not None:
            runs = runs.where(c.occurred_at >= since)
        moves = self._read(trajectory_points.events(since)) + self._read(runs)
        return sorted(moves, key=lambda move: move[2])

    def lane_entries(self) -> list[tuple[str, str, str, float]]:
        """`(event_id, task, lane, at)` for every lane change of every task, oldest first."""
        c = _machine_events.c
        return self._read(
            select(c.event_id, task_uuid.key_of(c.task_uuid), c.state, c.occurred_at)
            .where(_LANE)
            .order_by(*_STEP_ORDER)
        )

    def _read(self, query):
        with self.engine.connect() as db:
            return [tuple(row) for row in db.execute(query).all()]

    def lane_path(self, task: str) -> list[dict]:
        """`{at, from, to}` for each time the task changed lane, oldest first; a task never seen has none."""
        return self.lane_paths([task])[task]

    def lane_paths(self, tasks: Iterable[str]) -> dict[str, list[dict]]:
        """Each task's `lane_path`, read for all of them in two statements: the UUID each key names, then their lane changes."""
        c, keys = _machine_events.c, list(dict.fromkeys(tasks))
        if not keys:
            return {}
        paths: dict[str, list[tuple]] = {task: [] for task in keys}
        with self.engine.connect() as db:
            uuids = dict(zip(db.execute(select(*(task_uuid.of(task) for task in keys))).one(), keys, strict=True))
            rows = db.execute(
                select(c.task_uuid, c.occurred_at, _left(_machine_events), c.state, c.actor)
                .where(_LANE, c.task_uuid.in_(uuids))
                .order_by(*_STEP_ORDER)
            ).all()
        for uuid, *row in rows:
            paths[uuids[uuid]].append(tuple(row))
        return {task: _lane_hops(found) for task, found in paths.items()}

    def stays(self, tasks: Iterable[str], machine: str | None = None) -> dict[str, list[dict]]:
        """Each task's Stays on `machine`, or on every machine for None, oldest first, from their stored rows alone."""
        return task_stays(self.engine, tasks, machine)

    #: The Stay a `stay_rows` row holds, as `stays` answers it.
    stay_of = staticmethod(stay_of)

    def stay_rows(self, tasks: Iterable[str]) -> dict[str, list[tuple]]:
        """Each task's `stays` on every machine as hashable rows, which cost no decoding until `stay_of` reads one."""
        return stored_stays(self.engine, tasks)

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
        """The events of the task, or of the run with that id, on `flow` as `{at, event, state}` in order, and their
        count: a task's from its Trajectory points, a run's from its machine-event rows."""
        c = _machine_events.c
        with self.engine.connect() as db:
            rows = trajectory_points.path_of(db, task, flow)
            if not rows:
                query = select(c.occurred_at, c.event, c.state).where(c.run == task, c.machine == flow)
                rows = [tuple(row) for row in db.execute(query.order_by(*_STEP_ORDER)).all()]
        return machine_steps(self._machines[flow], rows)

    def trajectory(self, task: str) -> list[dict]:
        """The task's points, oldest first, as `{at, machine, event, state, version}`: each machine event on a drawn
        machine, from its stored point, and each lane the task entered (machine `board`, no event), with the state and
        machine version stored when it was recorded. A row recorded before they were kept is placed on the drawn machine, and has no version."""
        uuid = task_uuid.of(task)
        lane = _machine_events.c
        with self.engine.connect() as db:
            moves = trajectory_points.of_task(db, task)
            lanes = db.execute(
                select(lane.occurred_at, lane.state, lane.machine_version)
                .where(_LANE, lane.task_uuid == uuid)
                .order_by(*_STEP_ORDER)
            ).all()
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

    def machine_states(self, task: str) -> list[dict]:
        """Where the task stands now on each machine it took an event on, in the order it first did, as `{machine,
        state, since}`: `since` is when it entered that state, which an event that keeps it leaves; on a machine that keeps
        no history it is the time of its newest event."""
        now: dict[str, dict] = {}
        for point in self.trajectory(task):
            machine, state = point["machine"], point["state"]
            if machine != BOARD_MACHINE and now.get(machine, {}).get("state") != state:
                now[machine] = {"machine": machine, "state": state, "since": point["at"]}
        if (agent := self._board.machine_task("harness", task)) is not None:  # a machine that keeps no history
            now["harness"] = {"machine": "harness", "state": agent["state"], "since": agent["active"]}
        prs = [(pr["repo"], pr["number"]) for pr in self._board.stored_prs([task]).get(task, [])]
        if standing := self._rollups(*prs):  # stands where its newest rollup left it
            state, since = max(standing.values(), key=lambda held: held[1])
            now["pr-checks"] = {"machine": "pr-checks", "state": state, "since": since}
        return list(now.values())

    def task_events(self, task: str, since: float) -> list[dict]:
        """The task's events on every drawn machine since epoch `since`, oldest first, as `{at, machine, event, from,
        to}`.

        Each machine's states are placed from the task's first point, so an event's `from` is where the task stood
        before it even when that came before `since`.
        """
        with self.engine.connect() as db:
            rows = [point for point in trajectory_points.of_task(db, task) if point.machine in self._machines]
        tables = {machine: Transitions(self._machines[machine]) for machine in {point.machine for point in rows}}
        states = {machine: table.initial for machine, table in tables.items()}
        events = []
        for at, machine, event, stored, _ in rows:
            before = states[machine]
            states[machine] = _after(tables[machine], before, event, stored)
            if at >= since:
                events.append({"at": at, "machine": machine, "event": event, "from": before, "to": states[machine]})
        return events
