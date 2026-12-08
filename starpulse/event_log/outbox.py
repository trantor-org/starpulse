"""Publishes the outbox rows through the stream and deletes each once the stream acked it.

A row is written in the transaction of the state change that raised the event (`insert_event`), so the event is
published once that transaction commits and never when it rolls back. The drain follows the log's commit wake, so it
runs in one process whatever process wrote the row. A stream that is down leaves the rows, and the drain tries again; a row the stream refuses for good is logged and
deleted (its event stays in the log), so it never holds the rows behind it.
A restart finds the rows a crash left and publishes them: the stream's message ids absorb a row published but not yet deleted.
"""

import json
import logging

from sqlalchemy import delete, select

from starpulse.event_log.event_log import EventLog
from starpulse.event_log.stream import Rejected, Stream, subject_of
from starpulse.event_log.tables import event_outbox
from starpulse.event_log.wake import StopEvent

logger = logging.getLogger(__name__)
#: Moves when a row is written or deleted, so the drain wakes for those and no other commit.
SIGNAL = f"SELECT count(*), coalesce(max(id), 0) FROM {event_outbox.name}"
_BATCH = 500


def drain(log: EventLog, stream: Stream) -> None:
    """Publish every row and delete the ones acked; raises when the stream or the store does not answer."""
    while rows := pending_rows(log):
        done: list[int] = []
        try:
            for row in rows:
                body = json.dumps({"stream": row.stream, "event_id": row.event_id, "fields": row.fields})
                try:
                    stream.publish(subject_of(row.stream), body.encode(), row.event_id)
                except Rejected:
                    logger.exception("event outbox: event %s is refused by the stream and not published", row.event_id)
                done.append(row.id)
        finally:
            _delete(log, done)


def follow(log: EventLog, stream: Stream, stop: StopEvent) -> None:
    """Drain now and after each commit that moved the outbox, until `stop`; a failed drain runs again after the log's retry delay."""
    log.run_on_wake(stop, lambda: drain(log, stream), "event outbox: publishing failed; retrying", SIGNAL)


def pending_rows(log: EventLog) -> list:
    with log.engine.connect() as db:
        return list(db.execute(select(event_outbox).order_by(event_outbox.c.id).limit(_BATCH)))


def _delete(log: EventLog, ids: list[int]) -> None:
    if ids:
        with log.engine.begin() as db:
            db.execute(delete(event_outbox).where(event_outbox.c.id.in_(ids)))
