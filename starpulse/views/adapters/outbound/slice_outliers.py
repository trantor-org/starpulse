"""The series `SliceMetrics` cannot count, drawn at each scrape.

A counted gauge stays until its process is replaced, so a task that left the per-task window would stay. Each
settled task with a norm is kept instead as one entry of the `state` bucket's `OUTLIERS` map when it settles, and
forgotten once a later settle is `WINDOW_S` past it. `GET /api/v1/taskSpend` reads the same map. A scrape serves the
entries at or above the `[analytics]` `outlier_ratio` that settled within `WINDOW_S`, as the gauges
`starpulse_slice_task_norm_ratio`, `_steps_ratio` (its steps over its cell's median), `_wte_per_step_ratio`, `_wte` and
`_steps`, labelled `task`, `title`, `kind`, `size` and `profile`. `starpulse_size_goal_wte{size}` is each
`[analytics] size_goal_wte`.
"""

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from starpulse.event_log import kept
from starpulse.event_log.bucket import Bucket
from starpulse.history.model.spend import Weight

__all__ = ["OUTLIERS", "WINDOW_S", "exposition", "forget_before", "keep", "record"]

logger = logging.getLogger(__name__)

#: The map each settled task with a norm is kept in, by task: its `SliceMetrics._weighed` record.
OUTLIERS = "slice_metrics.settled"
#: How long a settled task stays in the per-task gauges, in seconds.
WINDOW_S = 30 * 86_400.0
_LABELS = ["task", "title", "kind", "size", "profile"]
#: Each per-task gauge by the record field it reads.
_SERIES = {
    "ratio": ("starpulse_slice_task_norm_ratio", "A settled task's spend over its norm"),
    "steps_ratio": ("starpulse_slice_task_steps_ratio", "A settled task's steps over its cell's median steps"),
    "wps_ratio": (
        "starpulse_slice_task_wte_per_step_ratio",
        "A settled task's weighted tokens per step over its cell's median",
    ),
    "wte": ("starpulse_slice_task_wte", "Weighted tokens a settled task spent"),
    "steps": ("starpulse_slice_task_steps", "Agent steps a settled task spent"),
}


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


class _Series(Collector):
    def __init__(self, goals: Iterable[tuple[int, float]], records: Mapping[str, Mapping[str, Any]]) -> None:
        self._goals, self._records = goals, records

    def collect(self) -> list[GaugeMetricFamily]:
        goals = GaugeMetricFamily(
            "starpulse_size_goal_wte", "Weighted tokens a task of each size should stay under", labels=["size"]
        )
        for size, goal in self._goals:
            goals.add_metric([str(size)], goal)
        families = {field: GaugeMetricFamily(name, text, labels=_LABELS) for field, (name, text) in _SERIES.items()}
        for task, record in sorted(self._records.items()):
            labels = [task, record["title"], record["kind"], record["size"], record["profile"]]
            for field, family in families.items():
                if record.get(field) is not None:
                    family.add_metric(labels, record[field])
        return [goals, *families.values()]


def exposition(state: Bucket, goals: Iterable[tuple[int, float]], ratio: float, now: float) -> str:
    """The size goals and the gauges of each task that settled in the last `WINDOW_S` at `ratio` times its norm or more;
    the goals alone when the state cannot be read."""
    try:
        found = {
            task: record
            for task, record in kept.load_map(state, OUTLIERS).items()
            if record["at"] >= now - WINDOW_S and record["ratio"] >= ratio
        }
    except Exception:
        logger.warning("slice outliers: the kept tasks were not read", exc_info=True)
        found = {}
    registry = CollectorRegistry()
    registry.register(_Series(goals, found))
    return generate_latest(registry).decode()
