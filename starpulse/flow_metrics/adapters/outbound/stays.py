"""Each task's Stays, computed from its machine events, and the spend each holds, kept in `task_spend`.

A Stay is a state a task entered on a machine, from its `machine_events` row to the task's next row on that machine; a
row of a machine that keeps no history, or with no state, opens none. The session ledger adds each Model step once to
`task_spend`, on the newest such row of the task at the step's time on any machine, so a step that arrives after the move
it came before still counts in the Stay it came in. A Stay's spend is the rows of the events inside its time. Each
machine's Stays hold every event of their time, so spend sums within one machine.
"""

import json
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects import sqlite

from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import machine_events, task_spend
from starpulse.flow_metrics.model.spend import CLASSES, wte

__all__ = ["compacted", "of_tasks", "overcounted", "spend", "stay_of", "stored"]

#: What a point and a pair total.
_TOTALS = ("steps", *CLASSES, "compactions", "wte")
#: The columns of a point that `_POINTS` selects after its task key and time, in order.
_POINT = ("model", "effort", *_TOTALS)


def spend(db: Connection, steps: Iterable[Mapping[str, Any]]) -> None:
    """Add each of `steps`, a Model step naming its task, to the event the task was at at its time, under its model and
    effort; a step before the task's first Stay is at no event and is dropped."""
    for step in steps:
        if (event := _at(db, step["task"], step["at"])) is None:
            continue
        tokens = step["tokens"]
        _add(
            db,
            {"machine_event_id": event, "model": step["model"], "effort": step["effort"] or "", "steps": 1}
            | {name: tokens[name] for name in CLASSES}
            | {"compactions": 0, "wte": wte(tokens)},
        )


def compacted(db: Connection, task: str, times: Iterable[float]) -> None:
    """Count each of `times`, a compaction of a session billed to `task`, at the event the task was at then, under no
    model or effort; one before the task's first Stay is at no event and is dropped."""
    for at in times:
        if (event := _at(db, task, at)) is not None:
            row = {"machine_event_id": event, "model": "", "effort": ""} | dict.fromkeys(_TOTALS, 0)
            _add(db, row | {"compactions": 1})


def overcounted(engine: Engine, task: str, before: float) -> bool:
    """Whether two events of `task` earlier than `before`, when a call was stored once per machine, hold spend. A call
    stored after it lands on at most one of them, the task's newest then, so one event alone proves nothing."""
    e, s = machine_events.c, task_spend.c
    held = (
        select(s.machine_event_id)
        .join(machine_events, s.machine_event_id == e.id)
        .where(e.task_id == task_uuid.of(task), e.occurred_at < before)
    )
    with engine.connect() as db:
        return len(db.execute(held.distinct().limit(2)).all()) == 2


def _at(db: Connection, task: str, at: float) -> str | None:
    """The newest event of `task` that opens a Stay, at or before `at`."""
    e = machine_events.c
    held = (e.task_id == task_uuid.of(task), e.state.is_not(None), e.occurred_at <= at)
    return db.execute(select(e.id).where(*held).order_by(e.occurred_at.desc(), e.seq.desc()).limit(1)).scalar()


def _add(db: Connection, values: dict[str, Any]) -> None:
    s = task_spend.c
    row = sqlite.insert(task_spend).values(values)
    db.execute(
        row.on_conflict_do_update(
            index_elements=[s.machine_event_id, s.model, s.effort],
            set_={name: s[name] + row.excluded[name] for name in _TOTALS},
        )
    )


#: Each Stay of the tasks asked for, closed by the next event of its task on its machine (null while it is open).
#: One fixed statement that resolves each key: a statement per task outlasts a board read's budget.
_STAYS = (
    "WITH held AS (SELECT asked.value AS asked, event.task_id, event.machine, event.state, event.occurred_at AS entered_at, "
    "lead(event.occurred_at) OVER (PARTITION BY asked.value, event.task_id, event.machine "
    "ORDER BY event.occurred_at, event.seq) AS left_at "
    f"FROM json_each(:tasks) AS asked CROSS JOIN {machine_events.name} AS event "
    f"ON event.task_id = {task_uuid.stored_sql('asked.value')} "
    "WHERE event.state IS NOT NULL AND event.machine = coalesce(:machine, event.machine)) "
    "SELECT asked, task_id, machine, state, entered_at, left_at - entered_at, left_at FROM held "
    "WHERE (left_at IS NOT NULL OR :live) ORDER BY entered_at, machine"
)
#: Each spend row of the tasks asked for, with the time of its event; `quote` keeps every bit of the one REAL.
_POINTS = (
    f"SELECT asked.value, event.occurred_at, {', '.join(f'spent.{name}' for name in _POINT[:-1])}, quote(spent.wte) "
    f"FROM json_each(:tasks) AS asked CROSS JOIN {machine_events.name} AS event "
    f"ON event.task_id = {task_uuid.stored_sql('asked.value')} "
    f"JOIN {task_spend.name} AS spent ON spent.machine_event_id = event.id ORDER BY asked.value, event.occurred_at"
)


def of_tasks(
    engine: Engine, tasks: Iterable[str], machine: str | None = None, live: bool = False
) -> dict[str, list[dict[str, Any]]]:
    """Each state each of `tasks` has left, oldest first, on `machine` or on every machine when None, read by UUID for all
    of them at once: when it entered it, for how many `seconds` (None while it is open), whether it is `reconstructed`
    (never), and its `spend` per model and effort pair (`[]` for none). `live` adds the open ones."""
    return {task: [_stay(*row) for row in rows] for task, rows in _computed(engine, tasks, machine, live).items()}


def stored(
    engine: Engine, tasks: Iterable[str], machine: str | None = None, live: bool = False
) -> dict[str, list[tuple]]:
    """`of_tasks`' Stays as hashable rows, so a caller can key a cache on one: its `spend` still text."""
    computed = _computed(engine, tasks, machine, live)
    return {task: [(*row[:-1], json.dumps(row[-1])) for row in rows] for task, rows in computed.items()}


def _computed(engine: Engine, tasks: Iterable[str], machine: str | None, live: bool) -> dict[str, list[tuple]]:
    """Each Stay of `tasks` as (machine, state, entered at, seconds, spend pairs)."""
    found: dict[str, list[tuple]] = {task: [] for task in tasks}
    params = {"tasks": json.dumps(list(found)), "machine": machine or None, "live": live}
    with engine.connect() as db:
        stays = db.exec_driver_sql(_STAYS, params).all()
        points: dict[str, list[tuple]] = defaultdict(list)
        if stays:
            for task, at, *point in db.exec_driver_sql(_POINTS, params).all():
                points[task].append((at, *point))
    times = {task: [point[0] for point in held] for task, held in points.items()}
    for task, _, machine_name, state, entered_at, seconds, left_at in stays:
        held, at = points.get(task, []), times.get(task, [])
        inside = held[bisect_left(at, entered_at) : len(held) if left_at is None else bisect_left(at, left_at)]
        found[task].append((machine_name, state, entered_at, seconds, _pairs(inside) if inside else []))
    return found


def stay_of(row: tuple) -> dict[str, Any]:
    """The Stay a `stored` row holds."""
    return _stay(*row[:-1], json.loads(row[-1]))


def _stay(machine: str, state: str, entered_at: float, seconds: float | None, spent: list) -> dict[str, Any]:
    return {
        "machine": machine,
        "state": state,
        "enteredAt": entered_at,
        "seconds": seconds,
        "reconstructed": False,
        "spend": spent,
    }


def _pairs(points: Iterable[tuple]) -> list[dict[str, Any]]:
    """The model and effort pairs of the spend `points` of a Stay: their totals, in model then effort order."""
    pairs: dict[tuple[str, str], dict[str, Any]] = {}
    for _, model, effort, *counts, wte_text in points:
        totals = (*counts, float(wte_text))
        if (pair := pairs.get((model, effort))) is None:
            pairs[model, effort] = {"model": model, "effort": effort or None} | dict(zip(_NAMES, totals, strict=True))
        else:
            for name, value in zip(_NAMES, totals, strict=True):
                pair[name] += value
    return [pairs[key] for key in sorted(pairs)]


#: `_TOTALS` as a Stay's pair names them.
_NAMES = tuple({"cache_read": "cacheRead", "cache_write": "cacheWrite"}.get(name, name) for name in _TOTALS)
