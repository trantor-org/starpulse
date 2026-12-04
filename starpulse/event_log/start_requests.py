"""The start a task actor wants sent and the scheduler's admission gate lets through, and the start the scheduler could not make:
three states in the event log.

The task actor (Delivery) keeps a `want` for a resume, a revive (the resume of a task sent back with no session), a nudge
or a restart it has to send, or a `start` when the operator
moved an unheld task to In Progress; the scheduler loop decides each wanted start against the room left and keeps the
`admitted` ones, launching a `start` itself and keeping the session's url beside its admission. The two contexts meet only
here, so a refused start waits on the log's write that admits it, never on a clock.
"""

import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # annotation only: the event log opens the database stack, which the pulls worker loads late
    from starpulse.event_log.event_log import EventLog
    from starpulse.event_log.wake import StopEvent

WANTED = "starts.wanted"
ADMITTED = "starts.admitted"
FAILED = "starts.failed"
#: The starts the task actor wants of the gate, by the verb its want carries.
VERBS = ("enter", "resume", "revive", "nudge", "restart", "start")

_TRANSIENT = re.compile(r"did not answer|timed out|is still starting|claim was not recorded", re.I)


def wanted(log: EventLog) -> dict[str, dict[str, Any]]:
    """Each task whose start waits for the gate: its `verb` (`resume`, `revive` for the resume of a task sent back with no session, which draws a session slot, `nudge`, `restart`, `start` for a task the operator
    moved to In Progress, or `enter` for a task outside In Progress an automatic move would put there) and the `at` it was
    wanted."""
    _, kept = log.state(WANTED)
    return {task: row for task, row in kept.items() if isinstance(row, dict)} if isinstance(kept, dict) else {}


def _admissions(log: EventLog) -> dict[str, dict[str, Any]]:
    _, kept = log.state(ADMITTED)
    if not isinstance(kept, dict):
        return {}
    return {str(task): row if isinstance(row, dict) else {"at": row} for task, row in kept.items()}


def admitted(log: EventLog) -> dict[str, float]:
    """Each task the gate admitted, with the `at` of the want it admitted: a later want of the same task is a new ask."""
    return {task: float(row["at"]) for task, row in _admissions(log).items()}


def session_url(log: EventLog, task: str) -> str | None:
    """The url of the session the scheduler launched for `task`'s admitted `start`, which the page reads from the stream."""
    return _admissions(log).get(task, {}).get("url")


def want(log: EventLog, task: str, verb: str) -> None:
    """Ask the gate for `task`'s `verb` start; a want already kept is left as it is, so the loop is not woken again."""
    if (kept := wanted(log).get(task)) is None or kept["verb"] != verb:
        log.put_state_entry(WANTED, task, {"verb": verb, "at": time.time()})


def is_admitted(log: EventLog, task: str, verb: str) -> bool:
    """Whether the gate admitted the `verb` start now wanted for `task`."""
    kept = wanted(log).get(task)
    return kept is not None and kept["verb"] == verb and admitted(log).get(task) == kept["at"]


def withdraw(log: EventLog, task: str) -> None:
    """Take `task`'s want back: its start was sent, or no longer needed."""
    if task in wanted(log):
        log.put_state_entry(WANTED, task, None)


def admit(log: EventLog, grants: dict[str, float], urls: dict[str, str] | None = None) -> None:
    """Keep `grants` as the admitted starts, each with the session url `urls` holds for it, writing only a change, since
    each write wakes the task actor."""
    urls = urls or {}
    rows = {task: {"at": at, **({"url": urls[task]} if task in urls else {})} for task, at in grants.items()}
    if _admissions(log) != rows:
        log.put_state(ADMITTED, rows)


def follow_admitted(admitted: Callable[[], None], log: EventLog, stop: StopEvent) -> None:
    """Call `admitted` at each admission and once now, for a start admitted while the actor was down."""
    log.follow_state(ADMITTED, admitted, stop, thread_name="task-actor-admitted", catch_up=True)


def failed(log: EventLog) -> dict[str, str]:
    """Each task whose start the scheduler could not make, with the reason; the task actor parks it and takes it back."""
    _, kept = log.state(FAILED)
    return {task: reason for task, reason in kept.items() if isinstance(reason, str)} if isinstance(kept, dict) else {}


def fail(log: EventLog, task: str, reason: str) -> None:
    """Hand the task actor a start that failed, so the task parks in Needs attention with `reason`."""
    log.put_state_entry(FAILED, task, reason)


def forgive(log: EventLog, task: str) -> None:
    """Take a failed start back: the task actor parked the task, or it no longer needs one."""
    if task in failed(log):
        log.put_state_entry(FAILED, task, None)


def transient(text: str) -> bool:
    """Whether `text` names the board or the session-start service not answering or timing out, the task's first start
    still under way, or a started session whose claim a locked store dropped: the next start may pass, so neither the
    scheduler nor the task actor parks the task on it."""
    return _TRANSIENT.search(text) is not None


def held_elsewhere(text: str) -> bool:
    """Whether `text` refuses a start because another running session already holds the task: the task is running, so
    nothing failed, and a start sent again would only be stopped the same way."""
    return "is held by running session" in text


def follow_failed(failed: Callable[[], None], log: EventLog, stop: StopEvent) -> None:
    """Call `failed` at each failed start and once now, for a start that failed while the actor was down."""
    log.follow_state(FAILED, failed, stop, thread_name="task-actor-failed", catch_up=True)
