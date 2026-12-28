"""What a session event changes of a task's actor memory, as a function of the memory and the event.

It reads no store: the actor holds the lock, writes the changes and touches the task. A `None` change removes its key.
"""

from collections.abc import Mapping
from typing import Any, NamedTuple

from starpulse.actor.model import derivation
from starpulse.actor.model.derivation import SessionEvent
from starpulse.contracts.sessions.signals import QUIETED, trails
from starpulse.harness.model.harness import WOKE

STARTED = "SESSION_STARTED"
STOPPED = "SESSION_STOPPED"  # a turn's end, which trails a settle and says nothing of whether the session is idle
#: The events a session itself reports while it works: a dispatch is only sent to one.
AT_WORK = WOKE - {derivation.SESSION_DISPATCHED}
#: The harness events that become a task's newest session event, and so touch it.
ROW_EVENTS = frozenset(
    {derivation.SESSION_SETTLED, derivation.SESSION_ENDED, derivation.SESSION_REPLACED, derivation.SESSION_DISPATCHED}
)
#: Settles in a row that each say a hook kept their turn going, above which the task is parked.
BLOCKED_STOPS = 5
_PROMPTED = frozenset(
    {STARTED, derivation.SESSION_DISPATCHED, derivation.SESSION_ENDED}
)  # each begins or closes a turn
# a stop alone is none: a reply exported mid-turn stops too
_TURN_OVER = frozenset({derivation.SESSION_SETTLED, derivation.SESSION_ENDED})
_RESTATING = AT_WORK - {STARTED}  # a tool or skill use: of a session at work in an open turn, it says nothing new


class Moved(NamedTuple):
    """What one harness event does to a task's memory, and what it leaves the actor to do."""

    changes: dict[str, Any]
    #: Work on the task, which lifts a failed start's mark.
    works: bool
    #: The stop of a session an end kept busy: the end is carried out now.
    ends_closed: bool
    #: The turn a Stop hook blocked too often, which the actor parks; None for any other.
    looped: int | None


def unheard(kept: Mapping[str, Any], event: str, at: float) -> bool:
    """Whether harness `event` changes nothing of the session: one exported late, or a tool or skill use of a session
    already at work in an open turn that holds no slot wanted and no failed start. The first use after a stop changes
    `at_work`, so it is heard."""
    return trails(event, at, kept.get("quiet")) or (
        event in _RESTATING
        and bool(kept.get("at_work") and kept.get("turn_open"))
        and not {"slot_wanted", "start_ask"} & kept.keys()
    )


def _turn_changes(kept: Mapping[str, Any], event: str, works: bool, blocked: bool) -> tuple[dict[str, Any], int | None]:
    """The turn and settle counts `event` changes, and the turn that a Stop hook blocked too often."""
    changes: dict[str, Any] = {}
    looped = None
    if event in _TURN_OVER:  # opens or closes the turn; the settle or end that closes one derives its task itself
        changes["turn_open"] = None
    elif works:
        changes["turn_open"] = True
    if event in _TURN_OVER and not blocked:
        changes["question_turn"] = None
    if event == derivation.SESSION_SETTLED:
        changes["reopened"] = None  # a turn ran in it: its next end is a loss of its own
    if event in _PROMPTED:
        changes.update(settles=None, turns=kept.get("turns", 0) + 1)
    elif event == derivation.SESSION_SETTLED:
        settles = kept.get("settles", 0) + 1 if blocked else 0
        changes["settles"] = None if settles > BLOCKED_STOPS else settles or None
        if settles > BLOCKED_STOPS:
            looped = kept.get("turns", 0)
    return changes, looped


def moved(kept: Mapping[str, Any], event: str, at: float, *, blocked: bool = False, ends: bool = False) -> Moved | None:
    """What harness `event`, which happened `at`, changes of the memory `kept`, None for a wake older than the session's
    newest stop, settle or end. `blocked` is a settle whose turn a hook kept going; `ends` says the actor ends the
    sessions of closed lanes."""
    if event in AT_WORK and at < kept.get("quiet", 0.0):
        return None
    changes: dict[str, Any] = {}
    # A reopened session's first start is its launch, given nothing to read; the next is a prompt.
    reopening = event == STARTED and kept.get("reopened") in (True, "unanswered")
    if reopening:
        changes["reopened"] = "started"
    works = event in AT_WORK and not reopening
    if event in QUIETED or event == derivation.SESSION_ENDED:
        changes["quiet"] = max(at, kept.get("quiet", at))
    ends_closed = event == STOPPED and ends and "entered_end" in kept and "stop_end" not in kept
    if ends_closed:
        changes["stop_end"] = True  # the session an end kept busy stopped: the end is its turn's, as a settle is
    if event in WOKE and "slot_wanted" in kept:
        changes["slot_wanted"] = None  # a holder seen working waits for no slot
    if event != derivation.SESSION_DISPATCHED:  # a session sent to the task says nothing of the one at work
        changes["at_work"] = True if works else None
    turn, looped = _turn_changes(kept, event, works, blocked)
    changes.update(turn)
    if event == STARTED:  # a session began or took a prompt: the harness event a resume waits for
        if "ending" in kept and (seen := kept.get("session_event")):
            changes["lost_answered"] = SessionEvent(
                *seen
            ).seq  # it answers the end held for it: no later read finds that
        changes.update(resumed=None, release_due=None, revive=None, restarting=None, ending=None, stuck=None)
        changes.update(lost=None, unreachable=None, resume_held=None)  # a session at work answers a held loss
    return Moved(changes, works, ends_closed, looped)


def repeated(kept: Mapping[str, Any], event: str, session: str, at: float, rebind: bool) -> bool:
    """Whether the feed delivers the task's newest session event again."""
    seen = kept.get("session_event")
    return bool(seen) and tuple(seen[:4]) == (event, session, at, rebind)


def recorded(
    kept: Mapping[str, Any],
    event: str,
    session: str,
    at: float,
    *,
    rebind: bool = False,
    waiting: bool = False,
    again: bool = False,
    asleep: bool = False,
) -> dict[str, Any]:
    """The changes that make a settle, an end, a dispatch or a replacement the task's newest session event. `again` is a
    repeat delivery, which keeps its number; `asleep` a task that waits with its session ended for it."""
    boot = kept.get("booted", 0.0) if event == derivation.SESSION_ENDED else 0.0
    seen = kept.get("session_event")
    if seen and again:
        heard = SessionEvent(*seen)
        heard = heard._replace(boot=boot or heard.boot)  # a boot since its first delivery ended it
    else:
        heard = SessionEvent(event, session, at, rebind, (seen[4] if seen else 0) + 1, waiting, boot)
    changes: dict[str, Any] = {"session_event": list(heard)}
    if event == derivation.SESSION_SETTLED:
        changes["busy"] = None  # a settle is its own turn's: an earlier one's busy hold is over
    if boot:
        changes["booted"] = None
    if event == derivation.SESSION_ENDED and asleep:
        changes["lost_answered"] = heard.seq  # a slept session's end is no loss: `wake` has it
    return changes


def booted(at: float) -> dict[str, Any]:
    """The change a host boot `at` makes: the end of the session it took down is no fault of the task's."""
    return {"booted": at}
