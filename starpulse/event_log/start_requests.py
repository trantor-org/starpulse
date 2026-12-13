"""The starts waiting for room and the starts that failed: two states in the event log.

Sessions keeps a start it refused for want of room as `waiting`; the task actor sends it once room frees, and the
scheduler leaves it out of Ready work. The scheduler's own pick is a `waiting` start it writes, which the task actor
sends. The task actor keeps a start it could not make as `failed`, which it parks and the scheduler reads for a usage limit. The contexts meet only here, so a refused start waits on an event, never on a clock.
"""

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # annotation only: the event log opens the database stack, which the pulls worker loads late
    from starpulse.event_log.event_log import EventLog
    from starpulse.event_log.wake import StopEvent

WAITING = "starts.waiting"
FAILED = "starts.failed"
#: The starts that can wait for room, by the verb each carries.
VERBS = ("resume", "revive", "restart", "launch", "policy", "pick", "limit")

_TRANSIENT = re.compile(
    r"did not answer|timed out|no Claude account has room|is still starting|claim was not recorded|no \w+ headroom|task sessions are live"
    r"|has no \S.* yet|is not a session its harness confirms live",
    re.IGNORECASE,
)


def waiting(log: EventLog) -> dict[str, dict[str, Any]]:
    """Each task whose start waits for room: its `verb` (`resume`, `revive` for the resume of a task sent back with no
    session, `restart`, `launch` for a task the operator moved to In Progress unheld, `policy` for a session a policy's
    `start_session` asked for, `pick` for a task the scheduler picked, or `limit` for the resume of a session that
    stopped on its account's usage limit), the `at` it was first refused,
    whether it needs a `slot`, and the `dimension` that was full."""
    _, kept = log.state(WAITING)
    return {task: row for task, row in kept.items() if isinstance(row, dict)} if isinstance(kept, dict) else {}


def wait(log: EventLog, task: str, row: dict[str, Any]) -> None:
    """Keep `task`'s refused start waiting as `row`."""
    log.put_state_entry(WAITING, task, row)


def pick(log: EventLog, task: str, at: float, prompt: str = "Start", model: str = "", effort: str = "") -> None:
    """Hand the task actor the start of the task the scheduler picked: a `pick` start waiting from `at`, which the actor
    sends once Sessions has room and no live session holds the task. `prompt` is the session's prompt verb (`Verify` for the verify lane) and `model` and `effort` what a verify session runs on."""
    row = {
        "verb": "pick",
        "at": at,
        "slot": True,
        "dimension": "",
        "prompt": prompt,
        "model": model,
        "effort": effort,
    }
    wait(log, task, row)


def stop_waiting(log: EventLog, task: str) -> None:
    """Take `task`'s waiting start back."""
    if task in waiting(log):
        log.put_state_entry(WAITING, task, None)


def follow_waiting(changed: Callable[[], None], log: EventLog, stop: StopEvent) -> None:
    """Call `changed` at each change of the waiting starts and once now: a start newly refused holds no slot, so one
    refused before it may now fit."""
    adopt_gated_launches(log)
    log.follow_state(WAITING, changed, stop, thread_name="task-actor-waiting", catch_up=True)


def adopt_gated_launches(log: EventLog) -> None:
    """Keep waiting each operator launch an upgraded install's removed admission gate still held: no event derives it
    again, as one does every other start it held."""
    _, held = log.state("starts.wanted")
    if not held or not isinstance(held, dict):
        return
    for task, row in held.items():
        if isinstance(row, dict) and row.get("verb") == "start":
            wait(log, task, {"verb": "launch", "at": row["at"], "slot": True, "dimension": ""})
    log.put_state("starts.wanted", {})


def _rows(log: EventLog) -> dict[str, dict[str, Any]]:
    _, kept = log.state(FAILED)
    rows = kept.items() if isinstance(kept, dict) else ()
    return {task: row if isinstance(row, dict) else {"reason": row} for task, row in rows if row}


def failed(log: EventLog) -> dict[str, str]:
    """Each task whose start the scheduler could not make, with the reason; the task actor parks it and takes it back."""
    return {task: row["reason"] for task, row in _rows(log).items() if isinstance(row.get("reason"), str)}


def board_faults(log: EventLog) -> frozenset[str]:
    """The tasks of `failed` whose start failed on the board's own fault, not the task's."""
    return frozenset(task for task, row in _rows(log).items() if row.get("board_fault"))


def fail(log: EventLog, task: str, reason: str, board_fault: bool = False) -> None:
    """Hand the task actor a start that failed, so it parks the task with `reason`: in Waiting on the next deploy for a
    `board_fault`, else in Needs attention."""
    log.put_state_entry(FAILED, task, {"reason": reason, "board_fault": board_fault})


def forgive(log: EventLog, task: str) -> None:
    """Take a failed start back: the task actor parked the task, or it no longer needs one."""
    if task in failed(log):
        log.put_state_entry(FAILED, task, None)


def transient(text: str) -> bool:
    """Whether `text` names the board or the session-start service not answering or timing out, no room for the
    process, the task's first start still under way, a started session whose claim a locked store dropped, or a
    pane whose harness has not yet confirmed its id live (a fresh Cursor pane's conversation id, or any session the
    board's own live check has not caught up to): the next start may pass, so neither the scheduler nor the task
    actor parks the task on it, and the scheduler keeps retrying the one task rather than moving to the next Ready
    one each round."""
    return _TRANSIENT.search(text) is not None


def held_elsewhere(text: str) -> bool:
    """Whether `text` refuses a start because another running session already holds the task: the task is running, so
    nothing failed, and a start sent again would only be stopped the same way."""
    return "is held by running session" in text


def follow_failed(failed: Callable[[], None], log: EventLog, stop: StopEvent) -> None:
    """Call `failed` at each failed start and once now, for a start that failed while the actor was down."""
    log.follow_state(FAILED, failed, stop, thread_name="task-actor-failed", catch_up=True)
