"""The capacity inputs the board feeds: the review load and the sessions held.

Both read the feed's open tasks (`BoardFeed.open_tasks`), so the sampler stays independent of the feed.
"""

from collections.abc import Collection, Iterable, Mapping
from typing import Any

from starpulse.scheduler.model.harness_setting import DEFAULT

# A tool call runs at most ten minutes before its OTel result (p99 224 s over a week on one host); thrice that with no OTel record or harness event is a dead session.
STALE_S = 1800.0


#: The points a task with no `size` field counts as.
UNSIZED_POINTS = 3


def points(task: Mapping[str, Any]) -> int:
    """A task's points: its `size` field, else `UNSIZED_POINTS`."""
    return int(task.get("size") or UNSIZED_POINTS)


def review_points(tasks: Iterable[Mapping[str, Any]], lane: str | None) -> int:
    """The points of the Board tasks in `lane`; no lane, no load."""
    return sum(points(task) for task in tasks if task["state"] == lane)


def sessions_held(tasks: Iterable[Mapping[str, Any]], working: str | None, ended: Collection[str]) -> int:
    """The sessions the host runs: each task in the `working` lane whose session record does not show it `ended`, idle
    on a wake or mid-turn.

    A held session is a resident process whether or not it is mid-turn, so a stalled downstream (CI, deliver) fills the
    sessions limit instead of piling up In Progress. It counts the operator's own sessions beside the scheduler's,
    because each takes the host's CPU and memory alike. A task that left the lane, or closed, holds no slot: its session
    is reaped or about to be, and a killed one never gets its Stop, so its harness machine reads `active` for `STALE_S`.
    A task whose session ended while the task kept its lane (a lost session awaiting its resume) runs no process.
    """
    return sum(task["state"] == working and task["id"] not in ended for task in tasks)


def slot_holders(
    tasks: Iterable[Mapping[str, Any]],
    working: str | None,
    runs: Mapping[str, Mapping[str, Any]],
    selected: str,
    ended: Collection[str],
    live: Mapping[str, str],
    harness: str,
) -> set[str]:
    """The tasks that hold one of `harness`'s session slots as Sessions counts them: each in the `working` lane whose
    session record does not show it `ended`, and each with a run not stopped. A task counts under the harness of its
    `live` session, else of its run, else, with neither, under `selected`.
    """
    held = {task["id"] for task in tasks if task["state"] == working and task["id"] not in ended}
    held |= {task for task, run in runs.items() if not run.get("stopped")}

    def on(task: str) -> str:
        if task in live:
            return live[task]
        return runs[task].get("harness", DEFAULT) if task in runs else selected

    return {task for task in held if on(task) == harness}
