"""The incident opens an agent asked for and the task actor has not yet made: one state in the event log.

The API keeps a request per incident source (`incident.<type>.<key>`); the task actor records the incident on its owner
task, parks the tasks its scope covers and publishes it, then takes the request back. The two meet only here, so an
open asked while the actor was down is made when it returns.
"""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # annotation only: the event log opens the database stack, which the API worker loads late
    from starpulse.event_log.event_log import EventLog
    from starpulse.event_log.wake import StopEvent

REQUESTED = "incidents.requested"
BOARD_DOWN = "starpulse"
"""The incident type its finder's CLI publishes itself, since it must reach the sessions while the board is down; the task
actor publishes every other type, and records and parks for this one without publishing it."""


def requested(log: EventLog) -> dict[str, dict[str, Any]]:
    """Each incident source whose open waits for the task actor: its `type`, `key`, `owner` task, `finder` session, the
    `finders` asked since the actor last took it, `failingPull`, the refs it `cites` and the `at` it was asked."""
    _, kept = log.state(REQUESTED)
    return {source: row for source, row in kept.items() if isinstance(row, dict)} if isinstance(kept, dict) else {}


def request(log: EventLog, source: str, row: dict[str, Any]) -> None:
    """Ask the task actor to open the incident `source` names. A request it has not yet taken keeps the first open's
    fields, adding the refs both cite and both finders, so its scope is the first's, as a join's is once recorded."""
    asked = {**row, "finders": [row["finder"]], "at": time.time()}
    log.put_state_entry(REQUESTED, source, asked, union=("cites", "finders"), renew=("at",))


def withdraw(log: EventLog, source: str, at: float) -> None:
    """Take the request back once the actor made it: a request asked again since, at another `at`, stays."""
    log.clear_state_entry_at(REQUESTED, source, at)


def follow_requested(requested: Callable[[], None], log: EventLog, stop: StopEvent) -> None:
    """Call `requested` at each request and once now, for one asked while the actor was down."""
    log.follow_state(REQUESTED, requested, stop, thread_name="task-actor-incidents", catch_up=True)
