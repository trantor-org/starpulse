"""Each task's Stays, kept in `stays` as they happen and never rebuilt.

The history write opens a Stay as a task enters a state on a machine and closes it with its length as the task leaves. Every
entry is a Trajectory point of the task, and the session ledger adds each Model step once, to the point its task was at
at the step's time, so a step that arrives after the move it came before still counts in the Stay it came in. A Stay's
spend is the points inside it, plus what its own `spend` column held before spend moved to the points; nothing adds to
that column now. Each machine's Stays hold every point of their time, so spend sums within one machine.

A move adds the spend of the Stay it ends to its daily report row, and a step that arrives later adds to the same row.
"""

import json
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import Connection, Engine, and_, func, select, update
from sqlalchemy.dialects import sqlite

from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import point_spend, stays
from starpulse.flow_metrics.adapters.outbound import daily_report
from starpulse.flow_metrics.model.spend import CLASSES, wte

__all__ = ["compacted", "enter", "of_tasks", "spend", "stay_of", "stored"]

#: What a point and a pair total.
_TOTALS = ("steps", *CLASSES, "compactions", "wte")
#: The columns of a point that a `stored` row holds, in order.
_POINT = ("model", "effort", *_TOTALS)


def enter(db: Connection, task: str, machine: str, state: str, at: float, last: tuple[float, str] | None) -> None:
    """Close the Stay `task` holds on `machine` with its length at `at`, and open one in `state` from `at`.

    `last`, the time and state of the task's move before on the machine, gives a reconstructed Stay of unknown spend
    when the task entered it before Stays were kept."""
    c = stays.c
    uuid = task_uuid.of(task)
    held = (c.task_id == uuid, c.machine == machine, c.seconds.is_(None), c.entered_at <= at)
    close = update(stays).where(*held).values(seconds=at - c.entered_at)
    closed = db.execute(close.returning(c.task_id, c.state, c.entered_at, c.spend)).all()
    for key, left, entered_at, own in closed:
        p = point_spend.c
        points = db.execute(select(point_spend).where(p.task_id == key, p.at >= entered_at, p.at < at)).mappings().all()
        if pairs := _pairs(own or [], points):
            total = sum(pair["steps"] for pair in pairs), sum(pair["wte"] for pair in pairs)
            daily_report.spent(db, machine, at, left, state, *total)
    keyed = {"task_id": uuid, "machine": machine}
    if not closed and last is not None and last[1] and last[0] <= at:
        before = keyed | {
            "state": last[1],
            "entered_at": last[0],
            "seconds": at - last[0],
            "reconstructed": True,
            "spend": None,
        }
        db.execute(sqlite.insert(stays).values(before).on_conflict_do_nothing())
    db.execute(
        sqlite.insert(stays).values(keyed | {"state": state, "entered_at": at, "spend": []}).on_conflict_do_nothing()
    )


def spend(db: Connection, steps: Iterable[Mapping[str, Any]]) -> None:
    """Add each of `steps`, a Model step naming its task, to the point the task was at at its time, under its model and
    effort; a step before the task's first Stay is at no point and is dropped."""
    c, p = stays.c, point_spend.c
    for step in steps:
        uuid = task_uuid.of(step["task"])
        at = db.execute(select(func.max(c.entered_at)).where(c.task_id == uuid, c.entered_at <= step["at"])).scalar()
        if at is None:
            continue
        tokens = step["tokens"]
        row = sqlite.insert(point_spend).values(
            {"task_id": uuid, "at": at, "model": step["model"], "effort": step["effort"] or "", "steps": 1}
            | {name: tokens[name] for name in CLASSES}
            | {"compactions": 0, "wte": wte(tokens)}
        )
        db.execute(
            row.on_conflict_do_update(
                index_elements=[p.task_id, p.at, p.model, p.effort],
                set_={name: p[name] + row.excluded[name] for name in _TOTALS},
            )
        )
        _report_late(db, uuid, step["at"], wte(tokens))


def compacted(db: Connection, task: str, times: Iterable[float]) -> None:
    """Count each of `times`, a compaction of a session billed to `task`, at the point the task was at then, under no
    model or effort; one before the task's first Stay is at no point and is dropped."""
    c, p = stays.c, point_spend.c
    uuid = task_uuid.of(task)
    for at in times:
        held = db.execute(select(func.max(c.entered_at)).where(c.task_id == uuid, c.entered_at <= at)).scalar()
        if held is None:
            continue
        row = sqlite.insert(point_spend).values(
            {"task_id": uuid, "at": held, "model": "", "effort": ""} | dict.fromkeys(_TOTALS, 0) | {"compactions": 1}
        )
        db.execute(
            row.on_conflict_do_update(
                index_elements=[p.task_id, p.at, p.model, p.effort], set_={"compactions": p.compactions + 1}
            )
        )


def _report_late(db: Connection, uuid: Any, at: float, spent: float) -> None:
    """Add a step of `at` to the daily report row of every move that already ended a Stay holding that time."""
    c, nxt = stays.c, stays.alias("next")
    end = c.entered_at + c.seconds
    entered = and_(nxt.c.task_id == c.task_id, nxt.c.machine == c.machine, nxt.c.entered_at == end)
    ended = db.execute(
        select(c.machine, end, c.state, nxt.c.state)
        .join_from(stays, nxt, entered)
        .where(c.task_id == uuid, c.entered_at <= at, end > at, c.reconstructed.is_(False))
    )
    for machine, left_at, left, state in ended.all():
        daily_report.spent(db, machine, left_at, left, state, 1, spent)


#: Each point inside the Stay `held`, as the JSON of its `_POINT` columns; `quote` keeps every bit of the one REAL.
_INSIDE = (
    f"SELECT json_group_array(json_array({', '.join(_POINT[:-1])}, quote(wte))) FROM {point_spend.name} AS point "
    "WHERE point.task_id = held.task_id AND point.at >= held.entered_at "
    "AND point.at < held.entered_at + coalesce(held.seconds, 1e18)"
)
#: One fixed statement that resolves each key and reads its Stays: a statement per step outlasts a board read's budget.
_STORED = (
    f"SELECT asked.value, machine, state, entered_at, seconds, reconstructed, spend, ({_INSIDE}) "
    f"FROM json_each(:tasks) AS asked CROSS JOIN {stays.name} AS held ON task_id = {task_uuid.stored_sql('asked.value')} "
    "WHERE (seconds IS NOT NULL OR :live) AND machine = coalesce(:machine, machine) ORDER BY entered_at, machine"
)


def of_tasks(
    engine: Engine, tasks: Iterable[str], machine: str | None = None, live: bool = False
) -> dict[str, list[dict[str, Any]]]:
    """Each state each of `tasks` has left, oldest first, on `machine` or on every machine when None, read by UUID for all
    of them at once: when it entered it, for how many `seconds` (None while it is open), whether it is `reconstructed`,
    and its `spend` per model and effort pair (`[]` for none, None when unknown). `live` adds the open ones."""
    return {task: [stay_of(row) for row in rows] for task, rows in stored(engine, tasks, machine, live).items()}


def stored(
    engine: Engine, tasks: Iterable[str], machine: str | None = None, live: bool = False
) -> dict[str, list[tuple]]:
    """`of_tasks`' Stays as hashable rows, so a caller can key a cache on one: `spend` and the points inside the Stay
    still text."""
    found: dict[str, list[tuple]] = {task: [] for task in tasks}
    with engine.connect() as db:
        for task, *row in db.exec_driver_sql(
            _STORED, {"tasks": json.dumps(list(found)), "machine": machine or None, "live": live}
        ):
            found[task].append(tuple(row))
    return found


def stay_of(row: tuple) -> dict[str, Any]:
    """The Stay a `stored` row holds."""
    machine, state, entered_at, seconds, reconstructed, spent, points = row
    own, pairs = None if spent is None else json.loads(spent), None  # an unknown spend is stored as JSON null
    if own is not None:
        inside = [dict(zip(_POINT, point, strict=True)) for point in json.loads(points)]
        pairs = [_camel(pair) for pair in _pairs(own, [point | {"wte": float(point["wte"])} for point in inside])]
    return {
        "machine": machine,
        "state": state,
        "enteredAt": entered_at,
        "seconds": seconds,
        "reconstructed": bool(reconstructed),
        "spend": pairs,
    }


def _pairs(own: list[dict[str, Any]], points: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The model and effort pairs of a Stay: its `own` with the totals of `points` added, in model then effort order."""
    pairs = {(pair["model"], pair["effort"]): {"compactions": 0, **pair} for pair in own}
    for point in points:
        key = point["model"], point["effort"] or None
        pair = pairs.setdefault(key, {"model": key[0], "effort": key[1], **dict.fromkeys(_TOTALS, 0)})
        for name in _TOTALS:
            pair[name] += point[name]
    return sorted(pairs.values(), key=lambda pair: (pair["model"], pair["effort"] or ""))


def _camel(pair: dict[str, Any]) -> dict[str, Any]:
    return {_CAMEL.get(name, name): value for name, value in pair.items()}


_CAMEL = {"cache_read": "cacheRead", "cache_write": "cacheWrite"}
