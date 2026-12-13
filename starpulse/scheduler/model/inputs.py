"""The capacity inputs the board feeds: the review load and the sessions held.

Both read the feed's open tasks (`BoardFeed.open_tasks`), so the sampler stays independent of the feed.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from starpulse.scheduler.model.harness_setting import DEFAULT

# A tool call runs at most ten minutes before its TOOL_USED event; thrice that with no event is a dead session.
STALE_S = 1800.0


#: The points a task with no `size` field counts as.
UNSIZED_POINTS = 3


def points(task: Mapping[str, Any]) -> int:
    """A task's points: its `size` field, else `UNSIZED_POINTS`."""
    return int(task.get("size") or UNSIZED_POINTS)


def review_points(tasks: Iterable[Mapping[str, Any]], lane: str | None) -> int:
    """The points of the Board tasks in `lane`; no lane, no load."""
    return sum(points(task) for task in tasks if task["state"] == lane)


def sessions_held(tasks: Iterable[Mapping[str, Any]], working: str) -> int:
    """The sessions the host runs: each task in the `working` lane, idle on a wake or mid-turn.

    A held session is a resident process whether or not it is mid-turn, so a stalled downstream (CI, deliver) fills the
    sessions limit instead of piling up In Progress. It counts the operator's own sessions beside the scheduler's,
    because each takes the host's CPU and memory alike. A task that left the lane, or closed, holds no slot: its session
    is reaped or about to be, and a killed one never gets its Stop, so its harness machine reads `active` for `STALE_S`.
    """
    return sum(task["state"] == working for task in tasks)


def slot_holders(
    tasks: Iterable[Mapping[str, Any]], working: str | None, runs: Mapping[str, Mapping[str, Any]], selected: str
) -> set[str]:
    """The tasks that hold one of the `selected` harness's session slots as Sessions counts them: each in the `working`
    lane, and each with a run not stopped. A task with no run counts under `selected`.
    """
    held = {task["id"] for task in tasks if task["state"] == working}
    held |= {task for task, run in runs.items() if not run.get("stopped")}
    return {
        task
        for task in held
        if (selected if task not in runs else runs[task].get("harness", DEFAULT)) == selected
    }
