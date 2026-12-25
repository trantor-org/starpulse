"""The rows of `GET /api/v1/taskSpend`: one per completed task with its spend against the norm, weighed as the task's own
spend read weighs it."""

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from starpulse.contracts.filters import Term, holds
from starpulse.history.model.spend import PEER_HOURS, Weight

if TYPE_CHECKING:  # annotation only
    from starpulse.views.ports.signal_folds import SignalFoldReader

__all__ = ["task_spend_rows"]


def task_spend_rows(
    finished: Callable[[Sequence[Sequence[Term]]], list[dict[str, Any]]],
    folds: SignalFoldReader,
    groups: Sequence[Sequence[Term]],
    paged: Callable[[list[dict[str, Any]]], tuple[list[dict[str, Any]], str]],
    now: float,
) -> tuple[list[dict[str, Any]], int, str]:
    """The rows `paged` takes of those that meet `groups` (every group, by any one of its terms), oldest completion first;
    how many meet them in all; and `paged`'s token. A group on `completedOn` alone is read by the store; any other needs
    each task weighed first, and otherwise only the answered rows are weighed."""
    stored = [group for group in groups if all(term.field == "completedOn" for term in group)]
    weighed_first = [group for group in groups if group not in stored]
    found = finished(stored)
    if weighed_first:
        found = [
            row
            for row in _weighed(folds, found, now)
            if all(any(holds(term, row[term.field]) for term in group) for group in weighed_first)
        ]
    rows, token = paged(found)
    return rows if weighed_first else _weighed(folds, rows, now), len(found), token


def _weighed(folds: SignalFoldReader, tasks: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    weights = folds.weigh_many([task["key"] for task in tasks], now - PEER_HOURS * 3600)
    return [_row(task, weights[task["key"]]) for task in tasks]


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
