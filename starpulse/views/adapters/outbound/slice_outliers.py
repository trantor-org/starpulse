"""The figures of each settled task with a norm, and the size goals on `/metrics`.

A task's figures are kept as its `settled_spend` row when it settles, and dropped once a later settle is `WINDOW_S` past
it. `GET /api/v1/taskSpend` reads the rows; no metric names a task.
`starpulse_size_goal_wte{size}` is each `[analytics] size_goal_wte`.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from statistics import median
from typing import Any

from prometheus_client import CollectorRegistry, Gauge, generate_latest
from sqlalchemy import Engine, select

from starpulse.event_log.schema.tables import settled_spend, stored
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.writer import client
from starpulse.event_log.writer.writes import KeepSettledSpend
from starpulse.history.model.cells import MIN_N
from starpulse.history.model.spend import Weight

__all__ = ["WINDOW_S", "goal_exposition", "keep", "record", "take_in_map"]

#: The `state` bucket map the release before kept each settled task in, by task: a `record`.
_MAP = "slice_metrics.settled"
#: How long a settled task keeps its row, in seconds.
WINDOW_S = 30 * 86_400.0
_FIGURES = ("profile", "ratio", "wte", "steps", "steps_ratio", "wps_ratio")
#: How far the stored weight of a task's spend `before` a settle is from what its tokens weighed to the release that
#: kept `_MAP`, before revision c4f7a1d9e2b6; no row for a task with no spend then.
_MOVED = (
    "SELECT total(spent.wte) / total(spent.input + 5 * spent.output + 0.1 * spent.cache_read "
    "+ 1.25 * spent.cache_write) FROM tasks AS task "
    "JOIN machine_events AS event ON event.task_id = task.id "
    "JOIN task_spend AS spent ON spent.machine_event_id = event.id "
    'WHERE task."key" = :task AND event.occurred_on < :before GROUP BY task.id HAVING total(spent.wte) > 0'
)


def record(at: float, profile: str, weight: Weight) -> dict[str, Any]:
    """The figures of a task that settled `at` with `weight`, most of its spend on `profile`."""
    return {
        "at": at,
        "profile": profile,
        "ratio": weight.norm_ratio,
        "wte": weight.wte,
        "steps": weight.steps,
        "steps_ratio": weight.steps_ratio,
        "wps_ratio": weight.wte_per_step_ratio,
    }


def keep(engine: Engine, records: Mapping[str, Mapping[str, Any]], forget_before: float | None = None) -> None:
    """Keep each of `records` (its `at` the settle's time) as its task's row, and drop the rows settled before
    `forget_before`."""
    rows = [
        {"task": task, "settled_on": stored(held["at"])} | {name: held[name] for name in _FIGURES}
        for task, held in records.items()
    ]
    before = None if forget_before is None else stored(forget_before)
    client.write(engine, KeepSettledSpend(rows=rows, forget_before=before))


def take_in_map(engine: Engine, state: Bucket) -> None:
    """While the table is empty, take in the rows the release before kept in `state`, so a first start lists each task
    with the figures it settled with, at the stored weights."""
    with engine.connect() as db:
        if db.execute(select(settled_spend.c.id).limit(1)).first():
            return
    if held := kept.load_map(state, _MAP):
        keep(engine, _priced(engine, held))


# `held` moved as revision c4f7a1d9e2b6 moves a settled row: each task's `wte` by how much its own spend moved, and its
# ratios by that over the median move of the tasks of `held` in its cell of its profile, under `MIN_N` of them of its
# whole cell. A task with no spend keeps its figures.
def _priced(engine: Engine, held: Mapping[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    with engine.connect() as db:
        found = {
            task: db.exec_driver_sql(_MOVED, {"task": task, "before": stored(entry["at"])}).scalar()
            for task, entry in held.items()
        }
    moved = {task: by for task, by in found.items() if by is not None}
    peers: defaultdict[tuple[str, str, str | None], list[float]] = defaultdict(list)
    for task, by in moved.items():
        for profile in (held[task]["profile"], None):
            peers[held[task]["kind"], held[task]["size"], profile].append(by)
    priced = dict(held)
    for task, by in moved.items():
        entry = held[task]
        same = peers[entry["kind"], entry["size"], entry["profile"]]
        against = by / median(same if len(same) >= MIN_N else peers[entry["kind"], entry["size"], None])
        priced[task] = entry | {
            "wte": entry["wte"] * by,
            "ratio": entry["ratio"] * against,
            "wps_ratio": entry["wps_ratio"] and entry["wps_ratio"] * against,
        }
    return priced


def goal_exposition(goals: Iterable[tuple[int, float]]) -> str:
    """The size goals as exposition text."""
    registry = CollectorRegistry()
    gauge = Gauge(
        "starpulse_size_goal_wte",
        "Weighted tokens a task of each size should stay under",
        ["size"],
        registry=registry,
    )
    for size, goal in goals:
        gauge.labels(str(size)).set(goal)
    return generate_latest(registry).decode()
