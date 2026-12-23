"""Each task's Stays, computed from its machine events, and the spend each holds, kept in `task_spend`.

A Stay is a state a task entered on a machine, from its `machine_events` row to the task's next row on that machine; a
row of a machine that keeps no history, or with no state, opens none. The session ledger adds each Model step once to
`task_spend`, on the newest such row of the task at the step's time on any machine, so a step that arrives after the move
it came before still counts in the Stay it came in. A Stay's spend is the rows of the events inside its time. Each
machine's Stays hold every event of their time, so spend sums within one machine.
"""

import json
import uuid
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import Connection, Engine

from starpulse.event_log import session_tasks
from starpulse.event_log.pinned import connected
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import epoch_sql, machine_events, machine_states, machines, micros_sql, task_spend
from starpulse.event_log.tables import stored as stored_time
from starpulse.event_log.writer.client import send
from starpulse.event_log.writer.writes import AddSpend
from starpulse.history.model.spend import CLASSES, OPENED, wte

__all__ = ["add_spend", "keep_state_times", "of_tasks", "overcounted", "spend", "totals_in"]

#: What a point and a pair total, the two REAL ones last.
_OPENING = tuple(f"opening_{name}" for name in OPENED if name != "wte")
_TOTALS = ("steps", "background", *CLASSES, "compactions", *_OPENING, "wte", "opening_wte")
#: The columns of a point that `_POINTS` selects after its task key and time, in order.
_POINT = ("model", "effort", *_TOTALS)


def spend(db: Connection, steps: Iterable[Mapping[str, Any]], compactions: Iterable[tuple[str, float]] = ()) -> None:
    """Add each of `steps`, a Model step naming its task, to the event the task was at at its time, under its model and
    effort, and count each of `compactions`, the (task, time) of one in a session billed to the task, under no model or
    effort. One before the task's first Stay is at no event and is dropped.

    The events are looked up first, then one statement writes every row: on a connection that commits each statement the
    write lock is held only inside that insert, and none is taken when there is nothing to add."""
    _add(db, _rows(steps, compactions))


def _add(db: Connection, found: list[dict[str, Any]]) -> None:
    rows = [{"id": str(uuid.uuid7()), **row, "at": stored_time(row["at"])} for row in found]
    if not rows:
        return
    events = db.exec_driver_sql(_AT, {"rows": json.dumps(rows)}).scalars().all()
    held = [row | {"machine_event_id": event} for row, event in zip(rows, events, strict=True) if event is not None]
    if held:
        db.exec_driver_sql(_ADD, {"rows": json.dumps(held)})


def add_spend(
    engine: Engine,
    steps: Iterable[Mapping[str, Any]],
    compactions: Iterable[tuple[str, float]] = (),
    ran: tuple[str, str, str, str | None] | None = None,
    operation: str | None = None,
) -> None:
    """`spend` on `engine`'s store, with `ran`, the (harness, session, model, effort) of a session's main-thread work, kept
    on the session's binding: by the store's writer where this process routes to one, counted once however often it is
    sent, else here, each statement committing itself. The writer counts one `operation` once: a caller that may make
    the same call again names it, and None is a call of its own."""
    rows = _rows(steps, compactions)
    note = None if ran is None else dict(zip(("harness", "session", "model", "effort"), ran, strict=True))
    write = AddSpend(id=operation or str(uuid.uuid7()), steps=rows, ran=note)
    if (rows or note) and send(engine.url.database, write) is not None:
        return
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
        _add(db, rows)
        if ran is not None:
            session_tasks.ran(db, *ran)


def _rows(steps: Iterable[Mapping[str, Any]], compactions: Iterable[tuple[str, float]]) -> list[dict[str, Any]]:
    """The spend of each of `steps` and `compactions`: a row of the task, the time and the totals they add."""
    rows = [
        _row(
            step["task"],
            step["at"],
            step["model"],
            step["effort"] or "",
            step["tokens"],
            1,
            0,
            wte(step["tokens"]),
            int(step.get("background", False)),
            step.get("opening", False),
        )
        for step in steps
    ]
    none = dict.fromkeys(CLASSES, 0)
    return rows + [_row(task, at, "", "", none, 0, 1, 0) for task, at in compactions]


def _row(
    task: str,
    at: float,
    model: str,
    effort: str,
    tokens: Mapping[str, int],
    steps: int,
    compactions: int,
    weight: float,
    background: int = 0,
    opening: bool = False,
) -> dict[str, Any]:
    counts = {"steps": steps, "background": background, "compactions": compactions, "wte": weight} | {
        name: tokens[name] for name in CLASSES
    }
    counts |= {f"opening_{name}": counts[name] if opening else 0 for name in OPENED}
    return {"task": task, "at": at, "model": model, "effort": effort} | counts


#: Each task asked for with two events earlier than `:before` that hold spend.
_OVERCOUNTED = (
    f"SELECT asked.value FROM json_each(:tasks) AS asked CROSS JOIN {machine_events.name} AS event "
    f"ON event.task_id = {task_uuid.stored_sql('asked.value')} "
    f"WHERE event.occurred_on < :before AND EXISTS (SELECT 1 FROM {task_spend.name} AS spent "
    "WHERE spent.machine_event_id = event.id) GROUP BY asked.value HAVING count(*) >= 2"
)


def overcounted(engine: Engine, tasks: Iterable[str], before: float) -> set[str]:
    """Those of `tasks` with two events earlier than `before`, when a call was stored once per machine, that hold spend,
    read in one statement. A call stored after it lands on at most one of them, the task's newest then, so one event
    alone proves nothing."""
    params = {"tasks": json.dumps(list(dict.fromkeys(tasks))), "before": stored_time(before)}
    with engine.connect() as db:
        return {task for (task,) in db.exec_driver_sql(_OVERCOUNTED, params)}


#: The newest event of each row's task that opens a Stay, at or before the row's time, in the order of `:rows`.
_AT = (
    f"SELECT (SELECT event.id FROM {machine_events.name} AS event "
    f"WHERE event.task_id = {task_uuid.stored_sql("json_extract(asked.value, '$.task')")} "
    "AND event.state_id IS NOT NULL AND event.occurred_on <= json_extract(asked.value, '$.at') "
    "ORDER BY event.occurred_on DESC, event.seq DESC LIMIT 1) FROM json_each(:rows) AS asked ORDER BY asked.key"
)
_COLUMNS = ("id", "machine_event_id", "model", "effort", *_TOTALS)
#: Adds every row of `:rows`; `WHERE true` keeps SQLite from reading `ON CONFLICT` as a join's.
_ADD = (
    f"INSERT INTO {task_spend.name} ({', '.join(_COLUMNS)}) "
    f"SELECT {', '.join(f"json_extract(value, '$.{name}')" for name in _COLUMNS)} FROM json_each(:rows) WHERE true "
    "ON CONFLICT (machine_event_id, model, effort) DO UPDATE SET "
    + ", ".join(f"{name} = {name} + excluded.{name}" for name in _TOTALS)
)


#: The machine `:machine` names, and the name and key of the machine and state an event row holds.
_MACHINE = f"(SELECT id FROM {machines.name} WHERE name = :machine)"
_NAME = f"(SELECT name FROM {machines.name} WHERE id = event.machine_id)"
_KEY = f"(SELECT key FROM {machine_states.name} WHERE id = event.state_id)"

#: Each Stay of the tasks asked for, closed by the next event of its task on its machine (null while it is open).
#: One fixed statement that resolves each key: a statement per task outlasts a board read's budget.
#: `_STAYS` and `_POINTS` each answer one row, a JSON array of their rows: SQLite gives up Python's interpreter lock at
#: each row it steps, and beside another thread each step waits a switch interval (0.5 ms in the api worker) to take it
#: back. `quote` keeps every bit of a REAL, which JSON would round.
_STAYS = (
    f"WITH held AS (SELECT asked.value AS asked, event.task_id, {_NAME} AS machine, {_KEY} AS state,"
    " event.occurred_on AS entered_at, "
    "lead(event.occurred_on) OVER (PARTITION BY asked.value, event.task_id, event.machine_id "
    "ORDER BY event.occurred_on, event.seq) AS left_at "
    f"FROM json_each(:tasks) AS asked CROSS JOIN {machine_events.name} AS event "
    f"ON event.task_id = {task_uuid.stored_sql('asked.value')} "
    f"WHERE event.state_id IS NOT NULL AND (:machine IS NULL OR event.machine_id = {_MACHINE})) "
    f"SELECT json_group_array(json_array(asked, machine, state, quote({epoch_sql('entered_at')}), "
    f"quote(({micros_sql('left_at')} - {micros_sql('entered_at')}) / 1000000.0), quote({epoch_sql('left_at')})) "
    "ORDER BY entered_at, machine) FROM held "
    "WHERE (left_at IS NOT NULL OR :live)"
)
#: Each spend row of the tasks asked for, with the time of its event.
_POINTS = (
    f"SELECT json_group_array(json_array(asked.value, quote({epoch_sql('event.occurred_on')}), "
    f"{', '.join(f'spent.{name}' for name in _POINT[:-2])}, quote(spent.wte), quote(spent.opening_wte)) "
    "ORDER BY event.occurred_on) "
    f"FROM json_each(:tasks) AS asked CROSS JOIN {machine_events.name} AS event "
    f"ON event.task_id = {task_uuid.stored_sql('asked.value')} "
    f"JOIN {task_spend.name} AS spent ON spent.machine_event_id = event.id"
)


#: `moved`: each state each task asked for entered on a machine, and when it left. A row that repeats the state the task
#: holds opens no Stay, so an open Stay (no `left_at`) is never counted in part.
_MOVED = (
    "WITH seen AS (SELECT asked.value AS asked, event.task_id, event.state_id AS state, event.occurred_on AS at, event.seq, "
    "lag(event.state_id) OVER (PARTITION BY asked.value, event.task_id ORDER BY event.occurred_on, event.seq) AS held "
    f"FROM json_each(:tasks) AS asked CROSS JOIN {machine_events.name} AS event "
    f"ON event.task_id = {task_uuid.stored_sql('asked.value')} "
    f"WHERE event.state_id IS NOT NULL AND event.machine_id = {_MACHINE}), "
    "moved AS (SELECT asked, task_id, state, at, lead(at) OVER (PARTITION BY asked, task_id ORDER BY at, seq) AS left_at "
    "FROM seen WHERE state IS NOT held) "
)
#: Each task's closed Stays in one state of a machine, totalled in one statement.
_IN_STATE = _MOVED + (
    f"SELECT asked, total({micros_sql('left_at')} - {micros_sql('at')}) / 1000000.0, count(left_at) "
    f"FROM moved WHERE state = (SELECT id FROM {machine_states.name} WHERE machine_id = {_MACHINE} AND key = :state) "
    "GROUP BY asked"
)
#: Writes each task's closed Stays, totalled by state, to its row's `state_times`, which the fold extends at each move.
_KEEP_STATE_TIMES = _MOVED + (
    "UPDATE tasks SET state_times = found.times FROM ("
    "SELECT task_id, json_group_object(key, json_object('seconds', seconds, 'stays', stays)) AS times FROM ("
    f"SELECT task_id, state, total({micros_sql('left_at')} - {micros_sql('at')}) / 1000000.0 AS seconds, "
    "count(*) AS stays FROM moved WHERE left_at IS NOT NULL GROUP BY task_id, state) AS totalled "
    f"JOIN {machine_states.name} AS held_state ON held_state.id = totalled.state GROUP BY task_id"
    ") AS found WHERE tasks.id = found.task_id"
)


def keep_state_times(db: Connection, tasks: Iterable[str], machine: str) -> None:
    """Total the closed `stays` each of `tasks` made on `machine` into its row, for history the fold never saw."""
    db.exec_driver_sql(_KEEP_STATE_TIMES, {"tasks": json.dumps(list(tasks)), "machine": machine})


def totals_in(engine: Engine, tasks: Iterable[str], machine: str, state: str | None) -> dict[str, dict[str, Any]]:
    """The `seconds` and count of the closed `stays` each of `tasks` made in `state` on `machine`, zero for none."""
    found = {task: {"seconds": 0.0, "stays": 0} for task in tasks}
    params = {"tasks": json.dumps(list(found)), "machine": machine, "state": state}
    with connected(engine) as db:
        for task, seconds, count in db.exec_driver_sql(_IN_STATE, params):
            found[task] = {"seconds": seconds, "stays": count}
    return found


def of_tasks(
    engine: Engine, tasks: Iterable[str], machine: str | None = None, live: bool = False
) -> dict[str, list[dict[str, Any]]]:
    """Each state each of `tasks` has left, oldest first, on `machine` or on every machine when None, read by UUID for all
    of them at once: when it entered it, for how many `seconds` (None while it is open), whether it is `reconstructed`
    (never), and its `spend` per model and effort pair (`[]` for none). `live` adds the open ones."""
    found: dict[str, list[dict[str, Any]]] = {task: [] for task in tasks}
    params = {"tasks": json.dumps(list(found)), "machine": machine or None, "live": live}
    with engine.connect() as db:
        stays = json.loads(db.exec_driver_sql(_STAYS, params).scalar_one())
        points: dict[str, list[tuple]] = defaultdict(list)
        if stays:
            for task, at, *point in json.loads(db.exec_driver_sql(_POINTS, params).scalar_one()):
                points[task].append((float(at), *point))
    times = {task: [point[0] for point in held] for task, held in points.items()}
    for task, machine_name, state, entered, span, left in stays:
        entered_at, left_at = float(entered), None if left == "NULL" else float(left)
        held, at = points.get(task, []), times.get(task, [])
        inside = held[bisect_left(at, entered_at) : len(held) if left_at is None else bisect_left(at, left_at)]
        found[task].append(
            {
                "machine": machine_name,
                "state": state,
                "enteredAt": entered_at,
                "seconds": None if left_at is None else float(span),
                "reconstructed": False,
                "spend": _pairs(inside) if inside else [],
            }
        )
    return found


def _pairs(points: Iterable[tuple]) -> list[dict[str, Any]]:
    """The model and effort pairs of the spend `points` of a Stay: their totals, in model then effort order."""
    pairs: dict[tuple[str, str], dict[str, Any]] = {}
    for _, model, effort, *counts, wte_text, opening_text in points:
        totals = (*counts, float(wte_text), float(opening_text))
        if (pair := pairs.get((model, effort))) is None:
            pairs[model, effort] = {"model": model, "effort": effort or None} | dict(zip(_NAMES, totals, strict=True))
        else:
            for name, value in zip(_NAMES, totals, strict=True):
                pair[name] += value
    return [pairs[key] for key in sorted(pairs)]


#: `_TOTALS` as a Stay's pair names them.
_NAMES = tuple({"cache_read": "cacheRead", "cache_write": "cacheWrite"}.get(name, name) for name in _TOTALS)
