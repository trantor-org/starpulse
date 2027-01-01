"""The spend each task's Stays hold, kept in `task_spend`, and the closed Stays each state totals, kept on the task's row.

The session ledger adds each Model step once to `task_spend`, on the task's newest `machine_events` row that opens a Stay
(`history/application/queries/stays.py`) at the step's time on any machine, so a step that arrives after the move it came
before still counts in the Stay it came in.
"""

import json
import uuid
from collections.abc import Iterable, Mapping
from typing import Any

import _starpulse_sessions
from sqlalchemy import Connection, Engine

from starpulse.event_log.database.pinned import connected
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.schema.tables import machine_events, machine_states, micros_sql
from starpulse.event_log.writer.client import send
from starpulse.event_log.writer.writes import AddSpend
from starpulse.history.application.queries.stays import MACHINE, PARTS
from starpulse.history.model.spend import CLASSES, OPENED, wte

__all__ = ["add_spend", "keep_state_times", "spend", "totals_in"]


def spend(db: Connection, steps: Iterable[Mapping[str, Any]], compactions: Iterable[tuple[str, float]] = ()) -> None:
    """Add each of `steps`, a Model step naming its task, to the event the task was at at its time, under its model and
    effort, and count each of `compactions`, the (task, time) of one in a session billed to the task, under no model or
    effort. One before the task's first Stay is at no event and is dropped."""
    if rows := _rows(steps, compactions):
        _starpulse_sessions.add(db, AddSpend(id=str(uuid.uuid7()), steps=rows, ran=None).model_dump_json())


def add_spend(
    engine: Engine,
    steps: Iterable[Mapping[str, Any]],
    compactions: Iterable[tuple[str, float]] = (),
    ran: tuple[str, str, str, str | None] | None = None,
    operation: str | None = None,
) -> None:
    """`spend` on `engine`'s store, with `ran`, the (harness, session, model, effort) of a session's main-thread work, kept
    on the session's binding: by the store's writer where this process routes to one, else here in one transaction.
    Either counts one `operation` once: a caller that may make the same call again names it, and None is a call of its
    own."""
    rows = _rows(steps, compactions)
    note = None if ran is None else dict(zip(("harness", "session", "model", "effort"), ran, strict=True))
    write = AddSpend(id=operation or str(uuid.uuid7()), steps=rows, ran=note)
    if not (rows or note) or send(engine.url.database, write) is not None:
        return
    with engine.begin() as db:
        db.exec_driver_sql(
            "INSERT INTO spend_writes (id, at) "
            "VALUES (?, strftime('%Y-%m-%d %H:%M:%f', 'now') || '000') ON CONFLICT DO NOTHING",
            (write.id,),
        )
        if db.exec_driver_sql("SELECT changes()").scalar() == 0:
            return
        db.exec_driver_sql(
            "DELETE FROM spend_writes WHERE at < strftime('%Y-%m-%d %H:%M:%f', 'now', '-1 day') || '000'"
        )
        _starpulse_sessions.add(db, write.model_dump_json())


def _rows(steps: Iterable[Mapping[str, Any]], compactions: Iterable[tuple[str, float]]) -> list[dict[str, Any]]:
    """The spend of each of `steps` and `compactions`: a row of the task, the time and the totals they add."""
    rows = [
        _row(
            step["task"],
            step["at"],
            step["model"],
            step["effort"] or "",
            step["tokens"],
            int(step.get("steps", 1)),
            0,
            wte(step),
            int(step.get("background", False)),
            # an opening step is setup's, so it is no phase's building
            "opening" if step.get("opening") else "building" if step.get("building") else None,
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
    part: str | None = None,
) -> dict[str, Any]:
    counts = {"steps": steps, "background": background, "compactions": compactions, "wte": weight} | {
        name: tokens[name] for name in CLASSES
    }
    counts |= {f"{apart}_{name}": counts[name] if part == apart else 0 for apart in PARTS for name in OPENED}
    return {"task": task, "at": at, "model": model, "effort": effort} | counts


#: `moved`: each state each task asked for entered on a machine, and when it left. A row that repeats the state the task
#: holds opens no Stay, so an open Stay (no `left_at`) is never counted in part.
_MOVED = (
    "WITH seen AS (SELECT asked.value AS asked, event.task_id, event.state_id AS state, event.occurred_on AS at, event.seq, "
    "lag(event.state_id) OVER (PARTITION BY asked.value, event.task_id ORDER BY event.occurred_on, event.seq) AS held "
    f"FROM json_each(:tasks) AS asked CROSS JOIN {machine_events.name} AS event "
    f"ON event.task_id = {task_uuid.stored_sql('asked.value')} "
    f"WHERE event.state_id IS NOT NULL AND event.machine_id = {MACHINE}), "
    "moved AS (SELECT asked, task_id, state, at, lead(at) OVER (PARTITION BY asked, task_id ORDER BY at, seq) AS left_at "
    "FROM seen WHERE state IS NOT held) "
)
#: Each task's closed Stays in one state of a machine, totalled in one statement.
_IN_STATE = _MOVED + (
    f"SELECT asked, total({micros_sql('left_at')} - {micros_sql('at')}) / 1000000.0, count(left_at) "
    f"FROM moved WHERE state = (SELECT id FROM {machine_states.name} WHERE machine_id = {MACHINE} AND key = :state) "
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
