"""`starpulse_event_outbox_{rows,oldest_seconds}`: what the event outbox holds, read from the store at each scrape.

How long each event took from its commit to the stream's ack, `starpulse_event_outbox_publish_seconds{child}`, is
timed by the writer and counted by the worker it hands it to (`outbox.LATENCY`), served from prometheus_client's
multiprocess files.
"""

import time

from sqlalchemy import func, select

from starpulse.event_log.event_log import EventLog
from starpulse.event_log.tables import event_outbox


def depth(log: EventLog) -> str:
    with log.engine.connect() as db:
        rows, oldest = db.execute(select(func.count(), func.min(event_outbox.c.at))).one()
    age = time.time() - oldest.timestamp() if oldest is not None else 0.0
    return (
        "# HELP starpulse_event_outbox_rows Events committed and not yet acked by the stream\n"
        "# TYPE starpulse_event_outbox_rows gauge\n"
        f"starpulse_event_outbox_rows {rows}\n"
        "# HELP starpulse_event_outbox_oldest_seconds Age of the oldest event the stream has not acked\n"
        "# TYPE starpulse_event_outbox_oldest_seconds gauge\n"
        f"starpulse_event_outbox_oldest_seconds {max(age, 0.0):g}\n"
    )
