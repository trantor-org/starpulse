"""The moments a policy binds to, raised as the engine applies the event that makes them.

A task Event raises its entry on `task:moments` in the transaction that appends it, while a policy is on, so a writer in
any process raises it and the task actor, following the stream live, is touched by it. A machine's move is raised on
`machine:moves`. Nothing reads the History to find a moment. The actor acks a moment once its actions are taken, so
one it missed while the server was down is delivered again.
"""

import threading
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection
from sqlalchemy.exc import OperationalError

from starpulse.event_log.events import MOVES_STREAM
from starpulse.event_log.readers import MOMENTS
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.event_log.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.event_log import Entry, EventLog

__all__ = ["STREAM", "follow", "raise_events"]

STREAM = "task:moments"


def raise_events(db: Connection, rows: Sequence[Mapping[str, Any]]) -> None:
    """Raise one entry for each task Event of `rows`, just appended in `db`'s transaction, when a policy is on."""
    from starpulse.event_log.event_log import insert_event  # the log imports the store this is called from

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
        insert_event(db, STREAM, fields, f"moment:{row['event_id']}")


def follow(handle: Callable[[Entry, Callable[[], None]], None], log: EventLog, stop: StopEvent) -> threading.Thread:
    """Call `handle` with each moment, in the order raised, on a thread until `stop`, and an `ack` that `handle` or what
    it queues calls once every action of the moment is taken. A moment not acked is delivered again after a restart, so
    it is acted on at least once.
    """
    reader = log.read(MOMENTS, [STREAM, MOVES_STREAM])
    thread = threading.Thread(
        target=reader.run_acked, args=(handle, stop, (OperationalError,)), name="policy-moments", daemon=True
    )
    thread.start()
    return thread
