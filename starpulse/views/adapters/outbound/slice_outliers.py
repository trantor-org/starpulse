"""The figures of each settled task with a norm, and the size goals on `/metrics`.

A task's figures are kept as one entry of the `state` bucket's `OUTLIERS` map when it settles, and forgotten once a later
settle is `WINDOW_S` past it. `GET /api/v1/taskSpend` reads the map; no metric names a task.
`starpulse_size_goal_wte{size}` is each `[analytics] size_goal_wte`.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from prometheus_client import CollectorRegistry, Gauge, generate_latest

from starpulse.event_log import kept
from starpulse.event_log.bucket import Bucket
from starpulse.history.model.spend import Weight

__all__ = ["OUTLIERS", "WINDOW_S", "forget_before", "goal_exposition", "keep", "record"]

#: The map each settled task with a norm is kept in, by task: its `SliceMetrics._weighed` record.
OUTLIERS = "slice_metrics.settled"
#: How long a settled task stays in the map, in seconds.
WINDOW_S = 30 * 86_400.0


def record(at: float, title: str, cell: tuple[str, str, str], weight: Weight) -> dict[str, Any]:
    """The entry of a task that settled `at` with `weight`, `cell` its (profile, kind, size)."""
    profile, kind, size = cell
    return {
        "at": at,
        "title": title,
        "kind": kind,
        "size": size,
        "profile": profile,
        "ratio": weight.norm_ratio,
        "wte": weight.wte,
        "steps": weight.steps,
        "steps_ratio": weight.steps_ratio,
        "wps_ratio": weight.wte_per_step_ratio,
    }


def keep(state: Bucket, task: str, record: Mapping[str, Any]) -> None:
    """Keep `record` (its `at` the settle's time) as `task`'s entry."""
    kept.keep_entry(state, OUTLIERS, task, dict(record))


def forget_before(state: Bucket, at: float) -> None:
    """Drop each entry that settled before `at`."""
    for task, record in kept.load_map(state, OUTLIERS).items():
        if record["at"] < at:
            kept.keep_entry(state, OUTLIERS, task, None)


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
