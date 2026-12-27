"""The rows of `GET /api/v1/taskSpend`: one per completed task with its spend against the norm. A task with a
`settled_spend` row shows the figures it settled with; any other is weighed as the task's own spend read weighs it."""

from collections.abc import Callable, Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from starpulse.contracts.requests.filters import Term
from starpulse.history.model.spend import PEER_HOURS, Weight

if TYPE_CHECKING:  # annotation only
    from starpulse.views.ports.signal_folds import SignalFoldReader

__all__ = ["task_spend_rows"]


def task_spend_rows(
    finished: Callable[[Sequence[Sequence[Term]]], list[dict[str, Any]]],
    settled: Callable[[Collection[str]], Mapping[str, Mapping[str, Any]]],
    folds: SignalFoldReader,
    groups: Sequence[Sequence[Term]],
    paged: Callable[[list[dict[str, Any]]], tuple[list[dict[str, Any]], str]],
    now: float,
) -> tuple[list[dict[str, Any]], int, str]:
    """The rows `paged` takes of those that meet `groups` (every group, by any one of its terms), oldest completion first;
    how many meet them in all; and `paged`'s token. A `normRatio` term is met by a task's settled ratio alone, so no task
    is weighed to filter: only an answered row with no settled figures is."""
    found = finished(groups)
    rows, token = paged(found)
    return _figured(folds, rows, settled([row["taskId"] for row in rows]), now), len(found), token


def _figured(
    folds: SignalFoldReader, tasks: list[dict[str, Any]], settled: Mapping[str, Mapping[str, Any]], now: float
) -> list[dict[str, Any]]:
    unsettled = [task["key"] for task in tasks if task["taskId"] not in settled]
    weights = folds.weigh_many(unsettled, now - PEER_HOURS * 3600) if unsettled else {}
    return [
        _settled_row(task, record) if (record := settled.get(task["taskId"])) else _row(task, weights[task["key"]])
        for task in tasks
    ]


def _settled_row(task: dict[str, Any], record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **task,
        "kind": task["kind"] or "(none)",
        "profile": record["profile"] or None,
        "steps": record["steps"],
        "wte": record["wte"],
        "normWte": record["wte"] / record["ratio"] if record["ratio"] else None,
        "normRatio": record["ratio"],
        "stepsRatio": record["steps_ratio"],
        "wtePerStepRatio": record["wps_ratio"],
    }


def _row(task: dict[str, Any], weight: Weight | None) -> dict[str, Any]:
    ratios = None if weight is None or weight.overcounted else weight  # an overcounted spend reads high
    return {
        **task,
        "kind": task["kind"] or "(none)",
        "profile": weight and weight.profile,
        "steps": weight.steps if weight else 0,
        "wte": weight.wte if weight else 0.0,
        "normWte": ratios and ratios.norm_wte,
        "normRatio": ratios and ratios.norm_ratio,
        "stepsRatio": ratios and ratios.steps_ratio,
        "wtePerStepRatio": ratios and ratios.wte_per_step_ratio,
    }
