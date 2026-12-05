"""Each task's Stays, kept in `starpulse_stays` as they happen and never rebuilt.

The history write opens a Stay as a task enters a state on a machine and closes it with its length as the task leaves. Every
entry is a Trajectory point of the task, and the session ledger adds each Model step once, to the point its task was at
at the step's time, so a step that arrives after the move it came before still counts in the Stay it came in. A Stay's
spend is the points inside it, plus what its own `spend` column held before spend moved to the points; nothing adds to
that column now. Each machine's Stays hold every point of their time, so spend sums within one machine.

A move adds the spend of the Stay it ends to its daily report row, and a step that arrives later adds to the same row.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import Connection, Engine, and_, func, select, update
from sqlalchemy.dialects import sqlite

from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import point_spend, stays
from starpulse.flow_metrics.adapters.outbound import daily_report
from starpulse.flow_metrics.model.spend import CLASSES, wte

__all__ = ["enter", "of_tasks", "spend"]

#: What a point and a pair total.
_TOTALS = ("steps", *CLASSES, "wte")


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
        points = db.execute(select(point_spend).where(p.task_id == key, p.at >= entered_at, p.at < at)).all()
        if pairs := _pairs(own or [], points):
            total = sum(pair["steps"] for pair in pairs), sum(pair["wte"] for pair in pairs)
            daily_report.spent(db, machine, at, left, state, *total)
    keyed = {"task_id": uuid, "machine": machine}
    if not closed and last is not None and last[1] and last[0] <= at:
        before = keyed | {"state": last[1], "entered_at": last[0], "seconds": at - last[0], "reconstructed": True, "spend": None}
        db.execute(sqlite.insert(stays).values(before).on_conflict_do_nothing())
    db.execute(sqlite.insert(stays).values(keyed | {"state": state, "entered_at": at, "spend": []}).on_conflict_do_nothing())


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
            | {"wte": wte(tokens)}
        )
        db.execute(
            row.on_conflict_do_update(
                index_elements=[p.task_id, p.at, p.model, p.effort],
                set_={name: p[name] + row.excluded[name] for name in _TOTALS},
            )
        )
        _report_late(db, uuid, step["at"], wte(tokens))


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


def of_tasks(engine: Engine, tasks: Iterable[str], machine: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """Each state each of `tasks` has left, oldest first, on `machine` or on every machine when None, read by UUID for all
    of them at once: when it entered it, for how many `seconds`, whether it is `reconstructed`, and its `spend` per model
    and effort pair (`[]` for none, None when unknown)."""
    c, p = stays.c, point_spend.c
    found: dict[str, list[dict[str, Any]]] = {task: [] for task in tasks}
    with engine.connect() as db:
        keys = task_uuid.tokens(db, list(found))
        held = (c.task_id.in_(list(keys)), c.seconds.is_not(None), *([c.machine == machine] if machine else ()))
        rows = db.execute(
            select(c.task_id, c.machine, c.state, c.entered_at.label("enteredAt"), c.seconds, c.reconstructed, c.spend)
            .where(*held)
            .order_by(c.entered_at, c.machine)
        ).all()
        points: dict[str, list[Any]] = defaultdict(list)
        for point in db.execute(select(point_spend).where(p.task_id.in_(list(keys)))):
            points[point.task_id].append(point)
    for row in rows:
        stay = dict(row._mapping)
        uuid, own = stay.pop("task_id"), stay["spend"]
        if own is not None:
            since, until = stay["enteredAt"], stay["enteredAt"] + stay["seconds"]
            inside = [point for point in points[uuid] if since <= point.at < until]
            stay["spend"] = [_camel(pair) for pair in _pairs(own, inside)]
        for task in keys[uuid]:
            found[task].append(stay)
    return found


def _pairs(own: list[dict[str, Any]], points: Iterable[Any]) -> list[dict[str, Any]]:
    """The model and effort pairs of a Stay: its `own` with the totals of `points` added, in model then effort order."""
    pairs = {(pair["model"], pair["effort"]): dict(pair) for pair in own}
    for point in points:
        key = point.model, point.effort or None
        pair = pairs.setdefault(key, {"model": key[0], "effort": key[1], **dict.fromkeys(_TOTALS, 0)})
        for name in _TOTALS:
            pair[name] += getattr(point, name)
    return sorted(pairs.values(), key=lambda pair: (pair["model"], pair["effort"] or ""))


def _camel(pair: dict[str, Any]) -> dict[str, Any]:
    return {_CAMEL.get(name, name): value for name, value in pair.items()}


_CAMEL = {"cache_read": "cacheRead", "cache_write": "cacheWrite"}
