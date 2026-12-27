"""The rows of `GET /api/v1/taskSpend`: one per completed task that keeps a `settled_spend` row, with the figures it
settled with. No task is weighed by this read; a task's own spend read answers one that keeps no row."""

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from starpulse.contracts.requests.filters import Term

__all__ = ["task_spend_rows"]


def task_spend_rows(
    finished: Callable[[Sequence[Sequence[Term]], tuple[datetime, str] | None, int], tuple[list[dict[str, Any]], int]],
    groups: Sequence[Sequence[Term]],
    after: tuple[datetime, str] | None,
    size: int,
) -> tuple[list[dict[str, Any]], int, bool]:
    """The `size` rows past `after` of those `finished` keeps for `groups`, oldest completion first; how many it keeps in
    all; and whether a row follows them."""
    found, total = finished(groups, after, size + 1)  # one past: whether another follows
    return [_row(task) for task in found[:size]], total, len(found) > size


def _row(task: dict[str, Any]) -> dict[str, Any]:
    return task | {
        "kind": task["kind"] or "(none)",
        "profile": task["profile"] or None,
        "normWte": task["wte"] / task["normRatio"] if task["normRatio"] else None,
    }
