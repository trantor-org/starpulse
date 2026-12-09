"""The moments a policy binds to, raised as the engine applies the event that makes them.

A task Event raises its entry on `task:moments` in the transaction that appends it, while a policy is on, so a writer in
any process raises it and the task actor, following the stream live, is touched by it. A machine's move is raised on
`machine:moves`. Nothing reads the History to find a moment. The actor's checkpoint moves past a moment once its
actions are taken, so one it missed while the server was down is read again.
"""

import threading
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection
from sqlalchemy.exc import OperationalError

from starpulse.event_log.events import MOVES_STREAM
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.event_log.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.event_log import Entry, EventLog

__all__ = ["CHECKPOINT", "STREAM", "follow", "raise_events"]

STREAM = "task:moments"
#: How far the policy actions got through `STREAM` and `MOVES_STREAM`.
CHECKPOINT = "policy:moments"


def raise_events(db: Connection, rows: Sequence[Mapping[str, Any]]) -> None:
    """Raise one entry for each task Event of `rows`, just appended in `db`'s transaction, when a policy is on."""
    from starpulse.event_log.event_log import insert_event  # the log imports the store this is called from

    try:
        if not PolicyRegistry.running(db):
            return
    except OperationalError:  # a store that predates its policies has none on
        return
    for row in rows:
        fields = {"task": row["subject_id"], "type": row["type"], "payload": row["payload"], "version": row["version"]}
        insert_event(db, STREAM, fields, f"moment:{row['event_id']}")


class _Acks:
    """The moments handed on and not yet acted on, and the checkpoint behind the oldest of them: a restart reads again
    from it, so a moment is acted on at least once."""

    def __init__(self, log: EventLog, position: int) -> None:
        self._log = log
        self._lock = threading.Lock()
        self._pending: set[int] = set()
        self._handed = self._saved = position

    def take(self, entry_id: int) -> None:
        with self._lock:
            self._pending.add(entry_id)
            self._handed = max(self._handed, entry_id)

    def ack(self, entry_id: int) -> None:
        with self._lock:
            self._pending.discard(entry_id)
            position = min(self._pending, default=self._handed + 1) - 1
            if position > self._saved:
                self._log.checkpoints.save(CHECKPOINT, position)
                self._saved = position


def follow(handle: Callable[[Entry, Callable[[], None]], None], log: EventLog, stop: StopEvent) -> threading.Thread:
    """Call `handle` with each moment, in the order raised, on a thread until `stop`, and an `ack` that `handle` or what
    it queues calls once every action of the moment is taken. A restart reads again from the oldest moment not acked; the first
    start reads none raised before it.
    """
    from starpulse.event_log.event_log import Tail

    streams = [STREAM, MOVES_STREAM]
    position, _ = log.checkpoints.load(CHECKPOINT)
    if position is None:  # a first start: nothing raised before it is run, and the checkpoint keeps that start
        position = Tail.live(log, STREAM, streams=streams).cursor or 0
        log.checkpoints.save(CHECKPOINT, position)
    tail = Tail(log, STREAM, after=position, streams=streams)
    acks = _Acks(log, position)

    def hand(entry: Entry) -> None:
        acks.take(entry.id)
        handle(entry, lambda: acks.ack(entry.id))

    thread = threading.Thread(
        target=tail.run, args=(hand, stop, (OperationalError,)), name="policy-moments", daemon=True
    )
    thread.start()
    return thread
