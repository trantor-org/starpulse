"""Each task's Stays, kept in `starpulse_stays` as they happen and never rebuilt.

The history write opens a Stay as a task enters a state on a machine and closes it with its length as the task leaves; the
session ledger adds each Model step to every Stay of its task that holds the step's time, so a step that arrives after
the move it came before goes to the Stay it came in. A step is spent once per machine: on the lane's Stay and on a flow
machine's Stay alike, since spend sums within one machine.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import Connection, Engine, or_, select, update
from sqlalchemy.dialects import sqlite

from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import stays
from starpulse.flow_metrics.model.spend import CLASSES, wte

__all__ = ["added", "enter", "of_tasks", "spend"]


def enter(db: Connection, task: str, machine: str, state: str, at: float, last: tuple[float, str] | None) -> None:
    """Close the Stay `task` holds on `machine` with its length at `at`, and open one in `state` from `at`.

    `last`, the time and state of the task's move before on the machine, gives a reconstructed Stay of unknown spend
    when the task entered it before Stays were kept."""
    c = stays.c
    uuid = task_uuid.of(task)
    held = (c.task_uuid == uuid, c.machine == machine, c.seconds.is_(None), c.entered_at <= at)
    closed = db.execute(update(stays).where(*held).values(seconds=at - c.entered_at)).rowcount
    keyed = {"task_uuid": uuid, "machine": machine}
    if not closed and last is not None and last[1] and last[0] <= at:
        before = keyed | {"state": last[1], "entered_at": last[0], "seconds": at - last[0], "reconstructed": True, "spend": None}
        db.execute(sqlite.insert(stays).values(before).on_conflict_do_nothing())
    db.execute(sqlite.insert(stays).values(keyed | {"state": state, "entered_at": at, "spend": []}).on_conflict_do_nothing())


def spend(db: Connection, steps: Iterable[Mapping[str, Any]]) -> None:
    """Add each of `steps`, a Model step naming its task, to the spend of every Stay of the task that holds its time,
    under its model and effort pair. A Stay whose spend is unknown stays unknown."""
    c = stays.c
    changed: dict[tuple[str, str, float], list[dict[str, Any]]] = {}
    for step in steps:
        held = db.execute(
            select(c.task_uuid, c.machine, c.entered_at, c.spend).where(
                c.task_uuid == task_uuid.of(step["task"]),
                c.entered_at <= step["at"],
                or_(c.seconds.is_(None), c.entered_at + c.seconds > step["at"]),
                c.spend.is_not(None),
            )
        )
        for uuid, machine, entered_at, pairs in held:
            key = uuid, machine, entered_at
            changed[key] = added(changed.get(key, pairs), step)
    for (uuid, machine, entered_at), pairs in changed.items():
        db.execute(
            update(stays).where(c.task_uuid == uuid, c.machine == machine, c.entered_at == entered_at).values(spend=pairs)
        )


def of_tasks(engine: Engine, tasks: Iterable[str], machine: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """Each state each of `tasks` has left, oldest first, on `machine` or on every machine when None, read by UUID for all
    of them at once: when it entered it, for how many `seconds`, whether it is `reconstructed`, and its `spend` per model
    and effort pair (`[]` for none, None when unknown)."""
    c = stays.c
    found: dict[str, list[dict[str, Any]]] = {task: [] for task in tasks}
    with engine.connect() as db:
        keys = task_uuid.tokens(db, list(found))
        held = (c.task_uuid.in_(list(keys)), c.seconds.is_not(None), *([c.machine == machine] if machine else ()))
        rows = db.execute(
            select(c.task_uuid, c.machine, c.state, c.entered_at.label("enteredAt"), c.seconds, c.reconstructed, c.spend)
            .where(*held)
            .order_by(c.entered_at, c.machine)
        ).all()
    for row in rows:
        stay = dict(row._mapping)
        spent = stay["spend"]
        stay["spend"] = None if spent is None else [_camel(pair) for pair in spent]
        for task in keys[stay.pop("task_uuid")]:
            found[task].append(stay)
    return found


def _camel(pair: dict[str, Any]) -> dict[str, Any]:
    return {_CAMEL.get(name, name): value for name, value in pair.items()}


_CAMEL = {"cache_read": "cacheRead", "cache_write": "cacheWrite"}


def added(pairs: list[dict[str, Any]], step: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A Stay's model and effort `pairs` with `step` counted in its pair; the pair a new one, in order, when absent."""
    model, effort, tokens = step["model"], step["effort"] or None, step["tokens"]
    pair = next((p for p in pairs if p["model"] == model and p["effort"] == effort), None)
    if pair is None:
        pair = {"model": model, "effort": effort, "steps": 0, **dict.fromkeys(CLASSES, 0), "wte": 0.0}
        pairs = sorted([*pairs, pair], key=lambda p: (p["model"], p["effort"] or ""))
    pair["steps"] += 1
    for name in CLASSES:
        pair[name] += tokens[name]
    pair["wte"] += wte(tokens)
    return pairs
