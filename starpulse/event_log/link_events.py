"""The link asks a session's `deliver` made and the task actor has not yet answered: the `task:link-requests` stream.

`deliver` publishes a CloudEvent of type `EVENT` on `ingest.<board>.<source>.<type>.<task>`; the ingest appends it here with the producer as its
`source` and the CloudEvent id as its `request`. The task actor reads each entry as it is appended, writes the link or
refuses it, and answers with a `link-written` or `link-refused` entry of the `MACHINE` on `machine:events`, which it also
publishes at once on `starpulse.<board>.task.<uuid>.<event>`, as the bridge does behind every other event (its publish of
the same entry is then a duplicate JetStream drops). A request appended while the actor was down is not answered:
`deliver` stops waiting for it and asks again.
"""

import logging
import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from starpulse.event_log.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.event_log import Entry, EventLog

__all__ = ["REFUSED"]

STREAM = "task:link-requests"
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
    """The fields of a link ask: its `data` as the session sent it, the CloudEvent id as `request`, its producer and the
    ask's `event` (`EVENT`, or `UNREQUESTED` to remove the link)."""
    return {**data, "request": request, "time": at, "source": source, "event": event}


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
