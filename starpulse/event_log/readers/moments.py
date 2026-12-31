"""The moments a policy binds to, raised as the engine applies the event that makes them.

A task Event raises its entry on `task:moments` in the transaction that appends it, while a policy is on, so a writer in
any process raises it and the task actor, following the stream live, is touched by it. A change no task Event makes,
the spend passing its norm, is raised there by the worker that weighs spend. A machine's move is raised on
`machine:moves`. Nothing reads the History to find a moment. The actor acks a moment once its actions are taken, so
one it missed while the server was down is delivered again.
"""

import threading
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection
from sqlalchemy.exc import OperationalError

from starpulse.event_log.readers.readers import DURABLE, MOMENTS
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.event_log.wakes.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import Entry, EventLog

__all__ = ["STREAM", "follow", "raise_events", "raise_over_norm"]

STREAM = "task:moments"


def raise_over_norm(log: EventLog, task: str) -> bool:
    """Raise that the spend of the task with the UUID `task` passed its norm's flag ratio; False when it was not
    appended. The entry's id names the task, so the actor acts on it once however often it is raised."""
    fields = {"task": task, "type": "OverNorm", "payload": {}, "version": 1}
    return log.publish(STREAM, fields, event_id=f"moment:over_norm:{task}") is not None


def raise_events(db: Connection, rows: Sequence[Mapping[str, Any]]) -> None:
    """Raise one entry for each task Event of `rows`, just appended in `db`'s transaction, when a policy is on."""
    from starpulse.event_log.log.event_log import queue_event  # the log imports the store this is called from

    try:
        if not PolicyRegistry.running(db):
            return
    except OperationalError:  # a store that predates its policies has none on
        return
    for row in rows:
        depth = str(
            row.get("correlation_id") or ""
        )  # the policy actions that led to the Event; none for a person's write
        fields = {
            "task": row["subject_id"],
            "type": row["type"],
            "payload": row["payload"],
            "version": row["version"],
            **({"depth": int(depth)} if depth.isdigit() else {}),
        }
        queue_event(db, STREAM, fields, f"moment:{row['event_id']}")


def follow(handle: Callable[[Entry, Callable[[], None]], None], log: EventLog, stop: StopEvent) -> threading.Thread:
    """Call `handle` with each moment and policy write, in the order queued, on a thread until `stop`, and an `ack` that
    `handle` or what it queues calls once every action of the entry is taken. An entry not acked is delivered again after
    a restart, so it is acted on at least once.
    """
    reader = log.read(MOMENTS, DURABLE[MOMENTS])
    thread = threading.Thread(
        target=reader.run_acked, args=(handle, stop, (OperationalError,)), name="policy-moments", daemon=True
    )
    thread.start()
    return thread
