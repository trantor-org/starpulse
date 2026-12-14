"""Publishes the outbox rows through the stream and deletes each once the stream acked it.

A row is written in the transaction of the state change that raised the event (`insert_event`), so the event is
published once that transaction commits and never when it rolls back. The drain follows the log's commit wake, so it
runs in one process whatever process wrote the row. A stream that is down leaves the rows, and the drain tries again; a row the stream refuses for good is logged and
deleted (its event stays in the log), so it never holds the rows behind it.
A restart finds the rows a crash left and publishes them: the stream's message ids absorb a row published but not yet deleted.

A process that appends also runs `relay`, which publishes its own committed rows from a thread of its own right after the commit, so
delivery does not wait on the drain's wake or on a delete; the drain stays as the backstop for what a crash or an outage left.
"""

import json
import logging
import queue
import threading
import time
from collections.abc import Callable, Sequence

from prometheus_client import CollectorRegistry, Histogram
from sqlalchemy import Row, delete, select

from starpulse.event_log.event_log import EventLog, pool_role
from starpulse.event_log.stream import Rejected, Stream, subject_of
from starpulse.event_log.tables import event_outbox
from starpulse.event_log.wake import StopEvent

logger = logging.getLogger(__name__)
#: The newest row's id: it names a row that a number cannot, since an emptied outbox numbers from the start again.
NEWEST = f"(SELECT event_id FROM {event_outbox.name} ORDER BY seq DESC LIMIT 1)"
#: Moves when a row is written or deleted, so the drain wakes for those and no other commit.
SIGNAL = f"SELECT count(*), {NEWEST} FROM {event_outbox.name}"
_BATCH = 500
#: Commit-to-ack seconds of each event this process published, by its pool role; under `serve` prometheus_client keeps
#: them in multiprocess mode, so the Page API serves every child's (`outbox_metrics`).
registry = CollectorRegistry()
LATENCY = Histogram(
    "starpulse_event_outbox_publish_seconds",
    "Seconds from an event's commit to the stream's ack",
    ["child"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
    registry=registry,
)


def drain(log: EventLog, stream: Stream) -> None:
    """Publish every row in order and delete the ones the stream took or refused for good; raises when the stream or the
    store does not answer."""
    while rows := pending_rows(log):
        done: list[str] = []
        try:
            for row in rows:
                try:
                    _time(row, stream.publish(*_message(row)))
                except Rejected:
                    logger.exception("event outbox: event %s is refused by the stream and not published", row.event_id)
                done.append(row.id)
        finally:
            _delete(log, done)


def _message(row: Row) -> tuple[str, bytes, str]:
    body = json.dumps({"stream": row.stream, "event_id": row.event_id, "fields": row.fields, "at": row.at})
    return subject_of(row.stream), body.encode(), row.event_id


def _time(row: Row, stored: bool) -> None:
    # A copy the stream already held is not timed, even after a publish whose ack was lost; a row an earlier release
    # wrote has no time
    if stored and row.at is not None:
        LATENCY.labels(pool_role()).observe(max(time.time() - row.at, 0.0))


def follow(log: EventLog, stream: Stream, stop: StopEvent) -> None:
    """Drain now and after each commit that moved the outbox, until `stop`; a failed drain runs again after the log's retry delay."""
    log.run_on_wake(stop, lambda: drain(log, stream), "event outbox: publishing failed; retrying", SIGNAL)


def pending_rows(log: EventLog) -> list:
    with log.engine.connect() as db:
        return list(db.execute(select(event_outbox).order_by(event_outbox.c.seq).limit(_BATCH)))


def _delete(log: EventLog, ids: list[str]) -> None:
    if ids:
        with log.engine.begin() as db:
            db.execute(delete(event_outbox).where(event_outbox.c.id.in_(ids)))


def _publish_burst(stream: Stream, rows: Sequence[Row], remove: Callable[[list[str]], None]) -> None:
    """Send `rows` together, time each as its ack arrives and pass the ids of those acked to `remove`, even when one raises."""
    done: list[str] = []

    def acked(n: int, stored: bool) -> None:
        _time(rows[n], stored)
        done.append(rows[n].id)

    try:
        stream.publish_all([_message(row) for row in rows], acked)
    finally:
        remove(done)


def relay(log: EventLog, stream: Stream) -> None:
    """Publish the rows this process commits from a thread of its own, each right after its commit, never waiting in the writer.

    The thread reads its rows by `event_id`, so a row rolled back (a savepoint) is never published. A burst is sent
    without waiting for each ack, so its events do not wait on each other's; a commit made meanwhile waits for the burst.
    A publish that fails leaves its row for `follow`'s drain. A second thread deletes the acked rows: a delete waits for the store's write lock,
    which would hold the next commit's publish behind it.
    """
    committed: queue.SimpleQueue[list[str]] = queue.SimpleQueue()
    acked: queue.SimpleQueue[list[str]] = queue.SimpleQueue()
    log.relay = committed.put

    def run() -> None:
        while True:
            ids = committed.get()
            while not committed.empty():  # a burst shares one read and one delete
                ids += committed.get_nowait()
            try:
                with log.engine.connect() as db:
                    rows = list(
                        db.execute(
                            select(event_outbox).where(event_outbox.c.event_id.in_(ids)).order_by(event_outbox.c.seq)
                        )
                    )
                _publish_burst(stream, rows, acked.put)
            except Exception as exc:  # the drain publishes what is left
                logger.warning("event outbox: relay left what failed of %d event(s) for the drain: %s", len(ids), exc)

    def remove() -> None:
        while True:
            ids = acked.get()
            while not acked.empty():
                ids += acked.get_nowait()
            try:
                _delete(log, ids)
            except Exception as exc:  # the drain publishes them again, which the stream drops, and deletes them
                logger.warning("event outbox: relay left %d published row(s) for the drain: %s", len(ids), exc)

    threading.Thread(target=run, name="event-relay", daemon=True).start()
    threading.Thread(target=remove, name="event-relay-delete", daemon=True).start()
