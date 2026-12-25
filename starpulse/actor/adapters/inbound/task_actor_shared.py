"""Names more than one task actor concern reads."""

import hashlib
import logging
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from typing import Any

from starpulse.actor.adapters.inbound.task_actor_index import View
from starpulse.actor.model import derivation
from starpulse.board.adapters.holder_idle import DISPATCHED
from starpulse.board.model.writes import Written
from starpulse.harness.model.harness import WOKE

#: The wiring module's name: log records and their queries keep it wherever a concern lives.
logger = logging.getLogger("starpulse.actor.adapters.inbound.task_actor")
#: The actor every write of the task actor names.
ACTOR = "starpulse/task-actor"
#: The machine whose phase is a task's lane.
BOARD = "board"
HOLDER_RESUME = "HOLDER_RESUME"


class Pass:
    """What the derivation running now did: whether it called a board hook, and whether it could not settle (a transient
    write failure, a hold it could not read), which keeps its digest from being kept as settled; whether it found the task
    `held`; and each task record it read, which it reads once (`read_in_pass`)."""

    __slots__ = ("held", "hooked", "records", "unsettled")

    def __init__(self) -> None:
        self.held = self.hooked = self.unsettled = False
        self.records: dict[str, tuple[int, Mapping[str, Any] | None]] = {}


PASS: ContextVar[Pass | None] = ContextVar("pass", default=None)


def read_in_pass(
    read: Callable[[str], Mapping[str, Any] | None], landed: Callable[[], int]
) -> Callable[[str], Mapping[str, Any] | None]:
    """`read`, answered within a derivation from the record it read first, so a pass judging many facts reads each task's
    record once; a board write in the pass forgets them (`forgetting`), and so does a memory write another thread
    landed since (`landed` counts them)."""

    def reading(name: str) -> Mapping[str, Any] | None:
        if (now := PASS.get()) is None:
            return read(name)
        stamp, held = landed(), now.records.get(name)
        if held is None or held[0] != stamp:
            held = now.records[name] = (stamp, read(name))
        return held[1]

    return reading


def forgetting(edit: Callable[..., Written]) -> Callable[..., Written]:
    """`edit`, after which the derivation running now reads each record again."""

    def editing(*args: Any, **kwargs: Any) -> Written:
        try:
            return edit(*args, **kwargs)
        finally:
            if (now := PASS.get()) is not None:
                now.records.clear()

    return editing


def note_hooked() -> None:
    """Note that the derivation running now called a board hook."""
    if (now := PASS.get()) is not None:
        now.hooked = True


def note_unsettled(why: bool = True) -> None:
    """Note, when `why`, that the derivation running now could not settle."""
    if why and (now := PASS.get()) is not None:
        now.unsettled = True


def is_unsettled() -> bool:
    """Whether the derivation running now could not settle."""
    return (now := PASS.get()) is not None and now.unsettled


#: The tasks whose lane change `_derive` is handling in this call, so it runs once.
CATCHING: ContextVar[frozenset[str]] = ContextVar("catching", default=frozenset())
#: The tasks whose start Sessions refused in the call running now, which a waiting start's check reads to keep that start.
BLOCKED: ContextVar[set[str] | None] = ContextVar("blocked", default=None)
#: The task whose session settle is deriving it: its answered ask closes a checked task with no pull request left.
SETTLING: ContextVar[str] = ContextVar("settling", default="")
#: Nudges or resumes a fault with no progress between gets before the next one moves the task to Needs attention: a
#: silent holder gets one nudge, whatever it has left, and a lost one one resume.
_ONE_TRY = 1
#: Seconds a dispatched or resumed session has to report its start; a healthy dispatch reports within seconds.
_START_BOUND_S = 300.0
#: The prefix of the deadline key that checks a resume's start, apart from a task's own overdue deadline.
_STARTED = "started:"
#: How long a working task may stay in one phase with no phase-final event before it is parked in Needs attention,
#: whatever its holder does, so a holder that neither finishes nor parks its phase is bounded.
PHASE_IDLE_S = 6 * 3600.0
#: The prefix of the deadline key that parks a task stalled in its phase, apart from its own overdue deadline.
_PHASE = "phase:"
#: The prefix of the deadline key that checks the session a restart resumes started.
_RESTARTED = "restarted:"
#: The bound on the next conversation of a holder whose last one ended.
_LEASE = "lease:"
#: The prefix of the deadline key that runs again a resume the board or the session-start service did not answer.
_RETRY = "retry:"
#: The prefix of the deadline key that runs again a closed-lane end whose reap failed (hc unreachable).
_REAP = "reap:"
_STOPPED = "SESSION_STOPPED"
_AT_WORK = WOKE - {DISPATCHED}  # the events a session itself reports while it works: a dispatch is only sent to one
#: The longest a delivery run lasts: its gates and push are bounded at three hours, and marking the PR ready follows.
RUN_MAX_S = 4 * 3600.0
_LAUNCH = "launch"  # the operator moved an unheld task in: the actor starts its session
#: The question and choices of a park for a session a hand could start.
HAND_START_ASK = ("Start one by hand or rescope?", ("start a session on it by hand", "rescope the task"))
_ASK = "ask"  # `POST /api/tasks/{id}/start` handed its start over: the actor launches it, room or none
#: The prefix of the deadline key that checks whether a working task's session went silent (`SILENCE_S`).
_SILENT = "silent:"
_ROOM = "room:"  # the deadline that tries again the starts refused for CPU or memory
#: The prefix of the deadline key that runs one call again: a write a locked board refused, a delivery run's end, a
#: pull request read to retry.
_OWED = "owed:"
#: The clock a freeze's `at` and a stalled park's nudge time are written on, the operator's.
_FREEZE_ZONE = derivation.PHOENIX


class Raced(RuntimeError):
    """A write that failed for a lost race (the database locked, or the task edited after it was judged): the operation
    that raised it runs again, judged anew, and what waits on it stays unacked until it has."""


def _run_left(delivery: Mapping[str, Any], now: float) -> float:
    """Seconds a queued delivery run may still be running, 0 when none is: it says so from `DELIVER_STARTED` to
    `DELIVER_FINISHED`, through every gate before its pull request opens, and no run lasts past `RUN_MAX_S`, so a
    finish that was never published holds nothing for good."""
    marks = ("DELIVER_STARTED", "DELIVER_FINISHED")
    last = next((step for step in reversed(delivery.get("trail") or ()) if step["event"] in marks), None)
    return max(0.0, last["at"] + RUN_MAX_S - now) if last and last["event"] == "DELIVER_STARTED" else 0.0


_LINTED = ("description", "model", "effort", "title", "type", "milestone", "impact", "urgency", "tier", "source")


def _lint_record(agent: Mapping[str, Any]) -> tuple[Any, ...]:
    """The parts of a task's record the board's release refusals read, which a repair changes and a comment does not."""
    return (
        *(agent.get(field) for field in _LINTED),
        tuple(agent["labels"]),
        tuple(agent.get("dependencies", ())),
        tuple(agent.get("references", ())),
    )


# The sessions an incident's record names as working its fault; an older record names its first finder only.
def _view(agent: Mapping[str, Any]) -> View:
    """The parts of a task's record the actor re-derives on: its lane, dependencies, pull requests, checked criteria,
    a digest of its final summary, its freeze, its milestone, the pull requests it delivers and its references (the Review guard reads them; a link the task already holds leaves its pull requests unchanged). A Done task the feed publishes as a dot (`done_dot`) holds neither dependencies nor pull requests."""
    ticks = tuple(
        (criterion["checked"], criterion.get("machine"), criterion.get("event"))  # a proof newly named may be met
        for criterion in agent.get("criteria", ())
    )
    return (
        agent["state"],
        tuple(agent.get("dependencies", ())),
        tuple(agent.get("prs", ())),
        ticks,
        hashlib.sha1((agent.get("final_summary") or "").strip().encode(), usedforsecurity=False).hexdigest()[:8],
        tuple(sorted((agent.get("frozen") or {}).items())),
        tuple(agent.get("delivered", ())),
        tuple(agent.get("references", ())),
        agent.get("milestone") or "",
    )


def _unpinned_why(written: Written) -> str:
    return f"{written.output}; the actor retries the hold: run start again" if written.transient else written.output
