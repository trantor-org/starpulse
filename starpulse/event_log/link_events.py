"""The link asks the task actor has not yet answered: the `task:link-requests` stream.

`deliver` publishes a CloudEvent of type `EVENT` on `ingest.<board>.<source>.<type>.<task>`; the ingest appends it here with the producer as its
`source` and the CloudEvent id as its `request`. The API's link routes append the same entry themselves (`ask`), with
`api` as its `source`, and wait here for the answer. The task actor reads each entry as it is appended, writes the link or
refuses it, and answers with a `link-written` or `link-refused` entry of the `MACHINE` on `machine:events`, which it also
publishes at once on `starpulse.<board>.task.<uuid>.<event>`, as the bridge does behind every other event (its publish of
the same entry is then a duplicate JetStream drops). A request appended while the actor was down is not answered:
`deliver` stops waiting for it and asks again.
"""

import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from starpulse.event_log import events as machine_events
from starpulse.event_log.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.event_log import Entry, EventLog

__all__ = ["REFUSED"]

STREAM = "task:link-requests"
#: How long the actor has to answer before an ask is unconfirmed.
WAIT_S = 10.0
#: The CloudEvents `type` of a link ask, which carries `task`, `role`, one of `ref` and `url`, `session` and `harness` in `data`.
EVENT = "link-requested"
#: The machine the task actor's answers are published under.
MACHINE = "task-link"
#: The CloudEvents `type` of a removal ask, which carries the same `data` as a link ask and names the link to remove.
UNREQUESTED = "link-unrequested"
WRITTEN = "link-written"
REMOVED = "link-removed"
REFUSED = "link-refused"
logger = logging.getLogger(__name__)


def entry(request: str, data: Mapping[str, Any], at: float, source: str, event: str = EVENT) -> dict[str, Any]:
    """The fields of a link ask: its `data` as the session sent it, the id its answer names as `request`, its producer and the
    ask's `event` (`EVENT`, or `UNREQUESTED` to remove the link)."""
    return {**data, "request": request, "time": at, "source": source, "event": event}


def ask(
    log: EventLog,
    data: Mapping[str, Any],
    event: str,
    *,
    wait_s: float = WAIT_S,
    stream: str = STREAM,
    machine: str = MACHINE,
) -> tuple[str, dict[str, Any]] | None:
    """Append the ask `data` of type `event` to `stream` of `log` and return the actor's answer to it, published under
    `machine`: its event and data. None when the log refuses the ask or no answer comes within `wait_s`."""
    request, stop = uuid4().hex, StopEvent()
    answers: list[tuple[str, dict[str, Any]]] = []

    def answered(entry: Entry) -> None:
        fields = entry.fields
        if fields.get("machine") == machine and fields["data"]["request"] == request:
            answers.append((fields["event"], fields["data"]))
            stop.set()

    reader = log.read(
        f"{machine}-answer-{request}", [machine_events.STREAM], live=True
    )  # before the append: none missed
    hang_guard = threading.Timer(wait_s, stop.set)
    if log.publish(stream, entry(request, data, time.time(), "api", event)) is None:
        stop.set()
    hang_guard.start()
    try:
        reader.run(answered, stop)
    finally:
        hang_guard.cancel()
    return answers[0] if answers else None


def follow(
    requested: Callable[[Mapping[str, Any]], None],
    log: EventLog,
    stop: StopEvent,
    stream: str = STREAM,
    name: str = "task-actor-links",
) -> threading.Thread:
    """Call `requested` with the fields of each ask appended to `stream` from now on, on a thread until `stop`; a raise is logged."""

    def handle(entry: Entry) -> None:
        try:
            requested(entry.fields)
        except Exception:  # an ask that fails is dropped, and its sender stops waiting for the answer
            logger.exception("%s: answering %s failed", stream, entry.fields.get("request"))

    thread = threading.Thread(
        target=log.read(name, [stream], live=True).run, args=(handle, stop), name=name, daemon=True
    )
    thread.start()
    return thread
