"""`starpulse_event_outbox_{rows,oldest_seconds}` and `starpulse_event_outbox_publish_seconds{child}`: what the event outbox holds and how
long each event took from its commit to the stream's ack.

The rows and the age of the oldest are read from the store at each scrape. Each process that publishes keeps its latency
histogram in the log's state (`outbox`), so the Page API relays every child's under its `child` label.
"""

import time
from collections.abc import Callable, Sequence

from sqlalchemy import func, select

from starpulse.event_log.event_log import EventLog
from starpulse.event_log.kept_text import kept_text
from starpulse.event_log.outbox import LATENCY_STATE
from starpulse.event_log.tables import event_outbox

LATENCY = "starpulse_event_outbox_publish_seconds"


def depth(log: EventLog) -> str:
    with log.engine.connect() as db:
        rows, oldest = db.execute(select(func.count(), func.min(event_outbox.c.at))).one()
    age = time.time() - oldest if oldest is not None else 0.0
    return (
        "# HELP starpulse_event_outbox_rows Events committed and not yet acked by the stream\n"
        "# TYPE starpulse_event_outbox_rows gauge\n"
        f"starpulse_event_outbox_rows {rows}\n"
        "# HELP starpulse_event_outbox_oldest_seconds Age of the oldest event the stream has not acked\n"
        "# TYPE starpulse_event_outbox_oldest_seconds gauge\n"
        f"starpulse_event_outbox_oldest_seconds {max(age, 0.0):g}\n"
    )


def metrics_of(log: EventLog, children: Sequence[str]) -> Callable[[], str]:
    """The depth, and the latency each of `children` kept as one histogram family; the latency is empty while none kept any."""
    kept = [kept_text(log, LATENCY_STATE + child) for child in children]

    def read() -> str:
        text = "".join(read() for read in kept)
        header = f"# HELP {LATENCY} Seconds from an event's commit to the stream's ack\n# TYPE {LATENCY} histogram\n"
        return depth(log) + (header + text if text else "")

    return read
