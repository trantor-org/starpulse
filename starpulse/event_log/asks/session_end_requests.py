"""The signals that a task's session looks ready to end, which the task actor answers: the `task:session-ends` stream.

The signal's sender publishes a CloudEvent of type `EVENT` on `ingest.<board>.<source>.<type>.<task>`; the ingest appends it here with the producer
as its `source` and the CloudEvent id as its `request`. The task actor reads each entry as it is appended and answers
with an `END` or `KEEP` entry of the `MACHINE` on `machine:events`, which the bridge publishes on
`starpulse.<board>.task.<uuid>.<event>`. A signal appended while the actor was down is not answered.
"""

import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from starpulse.event_log.asks import link_events
from starpulse.event_log.wakes.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import EventLog

__all__ = ["END", "KEEP"]

STREAM = "task:session-ends"
#: The CloudEvents `type` of the signal, which carries `task`, `idle` and, once the operator wrote, `operator_at` in `data`.
EVENT = "session-end-requested"
#: The machine the task actor's answers are published under.
MACHINE = "task-session"
END = "session-end"
KEEP = "session-keep"


def follow(requested: Callable[[Mapping[str, Any]], None], log: EventLog, stop: StopEvent) -> threading.Thread:
    """Call `requested` with the fields of each signal appended from now on, on a thread until `stop`; a raise is logged."""
    return link_events.follow(requested, log, stop, STREAM, "task-actor-session-ends")
