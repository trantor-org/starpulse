"""The start intents a hand-started session sends and the task actor has not yet answered: the `task:intents` stream.

A project's start command publishes a CloudEvent of type `EVENT` on `ingest.<board>.<source>.<type>.<task>`; the ingest appends it here with the producer
as its `source` and the CloudEvent id as its `request`. The task actor reads each entry as it is appended, adopts the
session as the task's holder or refuses it, and answers with an `ADOPTED` or `REFUSED` entry of the `MACHINE` on
`machine:events`, which the bridge publishes on `starpulse.<board>.task.<uuid>.<event>`. An intent appended while the actor
was down is not answered: `start` stops waiting for it and asks again.
"""

import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from starpulse.event_log.asks import link_events
from starpulse.event_log.wakes.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import EventLog

STREAM = "task:intents"
#: The CloudEvents `type` of a start intent, which carries the `task` and the `session` that starts it in `data`.
EVENT = "start-requested"
#: The machine the task actor's answers are published under.
MACHINE = "task-start"
ADOPTED = "start-adopted"
REFUSED = "start-refused"
#: How long the actor has to answer a switch before it is unconfirmed: a session on another machine starts in it.
SWITCH_WAIT_S = 60.0


def entry(request: str, data: Mapping[str, Any], at: float, source: str) -> dict[str, Any]:
    """The fields of a start intent: its `data` as the session sent it, the CloudEvent id as `request`, and its producer."""
    return {**data, "request": request, "time": at, "source": source}


def ask(answers: link_events.Answers, data: Mapping[str, Any]) -> tuple[str, dict] | None:
    """`link_events.Answers.ask` of the start intent `data`, as the take of `/api/v1` sends it."""
    return answers.ask(data, EVENT, stream=STREAM)


def ask_switch(answers: link_events.Answers, data: Mapping[str, Any]) -> tuple[str, dict] | None:
    """`ask` of the switch `data`, which waits `SWITCH_WAIT_S` as its answer follows a session's start."""
    return answers.ask(data, EVENT, stream=STREAM, wait_s=SWITCH_WAIT_S)


def follow(requested: Callable[[Mapping[str, Any]], None], log: EventLog, stop: StopEvent) -> threading.Thread:
    """Call `requested` with the fields of each intent appended from now on, on a thread until `stop`; a raise is logged."""
    return link_events.follow(requested, log, stop, STREAM, "task-actor-starts")
