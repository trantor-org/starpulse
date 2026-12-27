"""The rows of `GET /api/v1/taskSpend`: one per completed task with its spend against the norm. A task the settled map
holds shows the figures it settled with; any other is weighed as the task's own spend read weighs it."""

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

from starpulse.contracts.requests.filters import Term, holds
from starpulse.history.model.spend import PEER_HOURS, Weight

if TYPE_CHECKING:  # annotation only
    from starpulse.views.ports.signal_folds import SignalFoldReader

__all__ = ["task_spend_rows"]


def task_spend_rows(
    finished: Callable[[Sequence[Sequence[Term]], Collection[str] | None], list[dict[str, Any]]],
    folds: SignalFoldReader,
    groups: Sequence[Sequence[Term]],
    paged: Callable[[list[dict[str, Any]]], tuple[list[dict[str, Any]], str]],
    now: float,
) -> tuple[list[dict[str, Any]], int, str]:
    """The rows `paged` takes of those that meet `groups` (every group, by any one of its terms), oldest completion first;
    how many meet them in all; and `paged`'s token. A `normRatio` term is met by a task's settled ratio alone, so no task
    is weighed to filter: only an answered row the settled map lacks is."""
    stored = [group for group in groups if all(term.field == "completedOn" for term in group)]
    ratio_groups = [group for group in groups if all(term.field == "normRatio" for term in group)]
    mixed_groups = [group for group in groups if group not in stored and group not in ratio_groups]
    settled = folds.settled()
    keys = [key for key, record in settled.items() if _meets(ratio_groups, record)] if ratio_groups else None
    found = finished(stored, keys)
    if mixed_groups:
        found = [row for row in found if _meets(mixed_groups, settled.get(row["key"]), row["completedOn"])]
    rows, token = paged(found)
    return _figured(folds, rows, settled, now), len(found), token


def _meets(
    groups: Sequence[Sequence[Term]], record: Mapping[str, Any] | None, completed_on: datetime | None = None
) -> bool:
    """Whether a task with the settled `record`, completed `completed_on`, meets every group by any one of its terms."""
    ratio = record and record["ratio"]
    return all(any(holds(term, completed_on if term.field == "completedOn" else ratio) for term in g) for g in groups)


def _figured(
    folds: SignalFoldReader, tasks: list[dict[str, Any]], settled: Mapping[str, Mapping[str, Any]], now: float
) -> list[dict[str, Any]]:
    unsettled = [task["key"] for task in tasks if task["key"] not in settled]
    weights = folds.weigh_many(unsettled, now - PEER_HOURS * 3600) if unsettled else {}
    return [
        _settled_row(task, record) if (record := settled.get(task["key"])) else _row(task, weights[task["key"]])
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
