"""StarPulse's history store: a task's paths, kept past the streams' trim, in a SQLite database.

`database_url` in the config names the SQLite database; without one it is a file beside the config.
StarPulse owns these tables and creates them on first use.

Each `machine:events` entry (task- or run-keyed) is written here by the transaction that appends it to the event
log (`write_machine`), and a board adapter that reads a stream may record each lane change it reads, as a
`machine_events` row of the `board` machine.
The task's reads take the paths back from here.
"""

import logging
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import nullcontext
from functools import partial
from typing import Any
from uuid import uuid7

from sqlalchemy import (
    Alias,
    ColumnElement,
    Connection,
    Engine,
    String,
    Table,
    bindparam,
    delete,
    exists,
    func,
    or_,
    select,
    tuple_,
    union_all,
)
from sqlalchemy import event as sa_event
from sqlalchemy.dialects import sqlite

from starpulse.event_log import events as machine_events
from starpulse.event_log import held as held_reads
from starpulse.event_log import lane_events, machine_refs
from starpulse.event_log.event_log import WAL_SIZE_LIMIT, queue_event, store_engine
from starpulse.event_log.lane_import import Change
from starpulse.event_log.migrate import require_migrated
from starpulse.event_log.readmodel import rows, task_uuid
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.store.machine_registry import TASK_MACHINE
from starpulse.event_log.store.state_rows import state_index
from starpulse.event_log.tables import (
    BOARD_MACHINE,
    RUN_TRAIL_MACHINES,
    STATE_ONLY_MACHINES,
    epoch,
)
from starpulse.event_log.tables import machine_events as _machine_events
from starpulse.event_log.writer import client as writer_client
from starpulse.event_log.writer.upkeep import DeclareMachines
from starpulse.event_log.writer.writes import RecordLane
from starpulse.history.adapters.outbound import machine_moves, trajectory_rows
from starpulse.history.adapters.outbound.stays import (
    keep_state_times,
    totals_in,
)
from starpulse.history.adapters.outbound.stays import of_tasks as task_stays
from starpulse.history.model.spend import time_in_phases, worked_at_finish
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
#: The UUID of the task a written row names, built once for the same reason.
_TASK_UUID = task_uuid.of(bindparam("task_key"))
#: A key's newest row on a machine, the later of its newest by task and by run: each read in index order, and built
#: once, since building the `task_uuid.of` lookup per call cost more than running it.
_NEWER = union_all(
    *(
        select(*_STEP_ORDER, machine_refs.key_of(_machine_events.c.state_id).label("state"))
        .where(match == value, _machine_events.c.machine_id == machine_refs.id_of(bindparam("machine")))
        .order_by(*(o.desc() for o in _STEP_ORDER))
        .limit(1)
        .subquery()
        .select()
        for match, value in (
            (_machine_events.c.task_id, task_uuid.of(bindparam("key"))),
            (_machine_events.c.run, bindparam("key")),
        )
    )
).subquery()
_NEWEST = select(_NEWER).order_by(_NEWER.c.occurred_on.desc(), _NEWER.c.seq.desc()).limit(1)
#: The rows a run holds on a machine but the last recorded: an event with no task keeps only its latest state.
_OLDER_RUN_ROWS = delete(_machine_events).where(
    _machine_events.c.task_id.is_(None),
    _machine_events.c.run == bindparam("run"),
    _machine_events.c.machine_id == machine_refs.id_of(bindparam("machine")),
    _machine_events.c.seq
    < select(func.max(_machine_events.c.seq))
    .where(
        _machine_events.c.run == bindparam("run"),
        _machine_events.c.machine_id == machine_refs.id_of(bindparam("machine")),
    )
    .scalar_subquery(),
)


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

#: The `<source>/` a lane change's event id starts with, None for any: built once, with the statements below, since
#: building a statement per call cost more than running it.
_SOURCE = bindparam("source", type_=String())
_AT = bindparam("occurred_on", type_=_machine_events.c.occurred_on.type)
_STATE = bindparam("state_id", type_=String())


def _sent_by_source(c: Any) -> ColumnElement[bool]:
    return or_(_SOURCE.is_(None), func.substr(c.c.event_id, 1, func.length(_SOURCE)) == _SOURCE)


#: A task's last lane: its latest observation, the later insert on a tie; with a `source`, the change that source sent.
_LAST_LANE = (
    select(machine_refs.key_of(_machine_events.c.state_id), epoch(_machine_events.c.occurred_on))
    .where(_LANE, _machine_events.c.task_id == _TASK_UUID, _sent_by_source(_machine_events))
    .order_by(_machine_events.c.occurred_on.desc(), _machine_events.c.seq.desc())
    .limit(1)
)
_MOVE_COLUMNS = ("id", "event_id", "machine_id", "event", "actor", "occurred_on", "state_id", "machine_version_id")
_HELD_MOVE = _machine_events.alias("held_move")
#: A lane row of a task a row holds, unless the history holds its move (task, lane, time) already: a second writer of
#: the move adds nothing.
_LANE_MOVE = (
    sqlite.insert(_machine_events)
    .from_select(
        [*_MOVE_COLUMNS, "task_id"],
        select(
            *(
                _AT if name == "occurred_on" else _STATE if name == "state_id" else bindparam(name)
                for name in _MOVE_COLUMNS
            ),
            _TASK_UUID,
        ).where(
            task_uuid.holds(bindparam("task_key")),
            ~exists().where(
                _HELD_MOVE.c.machine_id == machine_refs.id_of(BOARD_MACHINE),
                _HELD_MOVE.c.task_id == _TASK_UUID,
                _HELD_MOVE.c.state_id == _STATE,
                _HELD_MOVE.c.occurred_on == _AT,
                _sent_by_source(_HELD_MOVE),
            ),
        ),
    )
    .on_conflict_do_nothing()
)


def _holds_move(db: Connection, task: str, source_name: str | None, status: str, at: float) -> bool:
    """Whether the history holds the task's move into `status` at `at`: a second writer of the move adds nothing."""
    c = _machine_events.c
    query = (
        select(c.id)
        .where(_LANE, c.task_id == task_uuid.of(task), machine_refs.key_of(c.state_id) == status, c.occurred_on == at)
        .limit(1)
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


def _lane_row(db: Connection, event_id: str, status: str, at: float, actor: str | None) -> dict[str, Any] | None:
    """The `board` machine event of a task entering lane `status` at `at`: it is the lane, and the event names it. None
    for a lane the Board machine has never declared, which is the lane of no row."""
    try:
        refs = machine_refs.ids(db, BOARD_MACHINE, status)
    except machine_refs.UndeclaredState:
        logger.warning(
            "history: lane %s of %s is no state of the %s machine, not recorded", status, event_id, BOARD_MACHINE
        )
        return None
    return {
        "event_id": event_id,
        "machine_id": refs.machine_id,
        "event": f"to_{status}",
        "actor": actor,
        "occurred_on": at,
        "state_id": refs.state_id,
        "machine_version_id": refs.machine_version_id,
    }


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

    def _insert(self, table: Table):
        return sqlite.insert(table)

    def record_machine(self, entry_id: str, fields: Mapping[str, Any]) -> None:
        """Write one machine event in its own transaction."""
        with self.engine.begin() as db:
            self.write_machine(db, entry_id, dict(fields))

    def write_machine(self, db: Connection, entry_id: str, fields: dict) -> None:
        task = fields.get("task")
        row = machine_row(entry_id, fields)
        if task and not task_uuid.held(db, task):  # an event of a task no row holds names it as a run, not as a task
            row["run"] = row["run"] or task
            task = None
        if row["occurred_on"] < machine_events.EARLIEST_TIME:
            logger.warning(
                "history: machine event %s timed %s is before %s, not recorded",
                row["event_id"],
                row["occurred_on"],
                machine_events.EARLIEST_TIME,
            )
        elif row["machine"] in STATE_ONLY_MACHINES:
            self._count_move(db, task, row, fields)
        else:
            state, before = self._entered(db, task, row)
            refs = machine_refs.ids(db, row["machine"], state)
            named = {name: value for name, value in row.items() if name != "machine"}
            stamp = {
                "task_id": _TASK_UUID,
                "machine_id": refs.machine_id,
                "state_id": refs.state_id,
                "machine_version_id": refs.machine_version_id,
            }
            insert = self._insert(_machine_events).values(named | stamp).on_conflict_do_nothing()
            written = db.execute(insert, {"task_key": task})
            if written.rowcount:
                if (edge := self._edge(row, before and before[1])) is not None:
                    self._queue_move(db, task, row, edge, _depth(fields))
                if not task and row["run"] is not None and row["machine"] not in RUN_TRAIL_MACHINES:
                    # an event with no task keeps only its latest state
                    db.execute(_OLDER_RUN_ROWS, {"run": row["run"], "machine": row["machine"]})

    def _count_move(self, db: Connection, task: str | None, row: dict, fields: Mapping[str, Any]) -> None:
        """Count the move the event takes, from the state its machine's row holds for the task or run (or its pull
        request): no row of the event is kept. The move's length runs from the row's last move."""
        if (key := task or row["run"]) is None:
            return
        edge, count = self._taken(key, row, fields)
        if edge is not None:
            self._queue_move(db, task, row, edge, _depth(fields))
        count()

    def _taken(
        self, key: str, row: Mapping[str, Any], fields: Mapping[str, Any]
    ) -> tuple[tuple[str, str] | None, Callable[[], None]]:
        """A state-only event's edge from where `key` stands now, and what counts its move."""
        before, since = self._standing(row["machine"], key, fields.get("data"))
        drawn = self._machines.get(row["machine"])
        table = None if drawn is None else Transitions(drawn)
        state = None if table is None else _after(table, before or table.initial, row["event"], None)
        count = partial(
            machine_moves.add,
            row["machine"],
            before or "",
            state or "",
            0.0 if since is None else row["occurred_on"] - since,
        )
        return self._edge(row, before), count

    def state_only(self, fields: Mapping[str, Any]) -> tuple[tuple[str, str] | None, Callable[[], None]]:
        """What the store's writer cannot read of a state-only machine's event: the edge it takes, and what counts its
        move once the writer has queued it. No edge, and nothing to count, for any other event."""
        row = machine_row("", fields)
        key = fields.get("task") or row["run"]
        if (
            row["machine"] not in STATE_ONLY_MACHINES
            or key is None
            or row["occurred_on"] < machine_events.EARLIEST_TIME
        ):
            return None, lambda: None
        return self._taken(key, row, fields)

    def _standing(self, machine: str, key: str, data: Mapping[str, Any] | None) -> tuple[str | None, float | None]:
        """The state `key` stands in on a state-only `machine` and since when: a harness task's or session's row in
        `machine_tasks`, a pull request's checks verdict as `check_standings` answers it (named by the event's data), else None."""
        if machine == "pr-checks":
            repository, number = (data or {}).get("repository"), (data or {}).get("pr")
            standing = self._check_standings(self.engine, ((repository, number),)) if repository and number else {}
            return next(iter(standing.values()), (None, None))
        agent = self._board.machine_task(machine, key)
        return (None, None) if agent is None else (agent["state"], agent["active"])

    def _edge(self, row: Mapping[str, Any], before: str | None) -> tuple[str, str] | None:
        """The edge the event takes from `before` on a machine history draws."""
        if (drawn := self._machines.get(row["machine"])) is None:
            return None
        table = Transitions(drawn)
        source = before or table.initial
        target = table.target(source, row["event"])
        return None if target is None else (source, target)

    def _queue_move(self, db: Connection, task: str | None, row: dict, edge: tuple[str, str], depth: int) -> None:
        """Put the edge on the log's moves stream, with the `depth` of policy actions that led to it."""
        move = {"machine": row["machine"], "event": row["event"], "from": edge[0], "to": edge[1]}
        named = {name: value for name, value in (("task", task), ("run", row["run"])) if value}
        led = {"depth": depth} if depth else {}
        queue_event(db, machine_events.MOVES_STREAM, move | named | led, f"move:{row['event_id']}")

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
        newest = (newest[0].timestamp(), newest[2]) if newest else None
        if machine is None:
            return None, (newest[0], newest[1] or "") if newest else None
        if newest is None:
            return _after(Transitions(machine), Transitions(machine).initial, row["event"], None), None
        if newest[1] is None:  # a row recorded before states were kept: place the path from its start
            mine = (
                or_(c.task_id == task_uuid.of(key), c.run == key),
                c.machine_id == machine_refs.id_of(row["machine"]),
            )
            rows = db.execute(
                select(epoch(c.occurred_on), c.event, machine_refs.key_of(c.state_id))
                .where(*mine)
                .order_by(*_STEP_ORDER)
            ).all()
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
            written = self._fold_lane(db, event_id, task, status, at, actor or (event or {}).get("actor"))
            if written and event is not None:
                queue_event(db, lane_events.STREAM, event, event_id)
        return written

    def _fold_lane(
        self, db: Connection, event_id: str, task: str, status: str, at: float, actor: str | None = None
    ) -> bool:
        states = state_index(db, TASK_MACHINE)
        status = states.key_of(status) or status
        name, slash, _ = event_id.partition("/")
        source = f"{name}/" if slash and name else None
        previous = db.execute(_LAST_LANE, {"task_key": task, "source": source}).first()
        last = None if previous is None else previous[0]
        left = None if last is None else states.key_of(last) or last
        if left == status:
            return False
        if (lane := _lane_row(db, event_id, status, at, actor)) is None:
            return False
        move = {**lane, "id": str(uuid7()), "task_key": task, "source": source}
        return bool(db.execute(_LANE_MOVE, move).rowcount)  # a lane no row holds is the lane of no task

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
                if _holds_move(db, task, name if slash and name else None, status, at):
                    continue
                if (lane := _lane_row(db, event_id, status, at, None)) is None:
                    continue
                row = lane | {"task_id": _TASK_UUID}
                insert = self._insert(_machine_events).values(row).on_conflict_do_nothing()
                if db.execute(insert, {"task_key": task}).rowcount:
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

    def lane_entries(self) -> list[tuple[str, str, str, float]]:
        """`(event_id, task, lane, at)` for every lane change of every task, oldest first."""
        c = _machine_events.c
        return self._read(
            select(c.event_id, task_uuid.key_of(c.task_id), machine_refs.key_of(c.state_id), epoch(c.occurred_on))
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

    def worked(self, tasks: Iterable[str], state: str | None) -> dict[str, dict]:
        """Each task's closed Stays in the Board lane `state`, as their total `seconds` and count."""
        return totals_in(self.engine, tasks, BOARD_MACHINE, state)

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

    def finish_time(
        self, task: str, at: float, working: str, ends: Collection[str | None]
    ) -> tuple[str | None, object, float] | None:
        """The task's `kind`, `size` and `working`-lane seconds, when the move at `at` is the first to take it from
        `working` to a lane of `ends` (`spend.worked_at_finish`); None for any other move."""
        worked = worked_at_finish(self.lane_path(task), at, working, ends)
        if worked is None:
            return None
        facts = self._facts([task], "kind", "size").get(task, {})
        return facts.get("kind"), facts.get("size"), worked

    def creation(self, task: str) -> dict | None:
        """`{at, by}` of the task's creation, `by` the session its `created_by` names; None for a task with no row."""
        return _creation(self._facts([task], "created_on", "created_by").get(task))

    def own_facts(self, task: str) -> dict[str, Any]:
        """The task's `planRevisions`, `sessions` (how many a claim pinned to it), `creation` and `stateTimes`, from one
        read of its row."""
        made = self._facts([task], "plan_revisions", "pins", "created_on", "created_by", "state_times").get(task)
        found = made or {}
        return {
            "planRevisions": found.get("plan_revisions", 0),
            "sessions": len(found.get("pins", [])),
            "creation": _creation(made),
            "stateTimes": found.get("state_times", {}),
        }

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
