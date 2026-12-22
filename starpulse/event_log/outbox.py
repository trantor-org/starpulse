"""The event outbox: a row per event, written in the transaction of the state change that raised it (`insert_event`,
`queue_event`), so the event is published once that transaction commits and never when it rolls back.

The store's writer alone publishes them (`rust/writer`'s `relay`): each row right after its commit, and at its start the
rows a crash left, under message ids by which the stream drops a copy published but not yet deleted. It deletes a row
once the stream took it.
"""

from prometheus_client import CollectorRegistry, Histogram

from starpulse.event_log.tables import event_outbox

#: The newest row's id: it names a row that a number cannot, since an emptied outbox numbers from the start again.
NEWEST = f"(SELECT event_id FROM {event_outbox.name} ORDER BY seq DESC LIMIT 1)"
#: Commit-to-ack seconds of each event the writer published, recorded by the worker the writer hands them to; under
#: `serve` prometheus_client keeps them in multiprocess mode, so the Page API serves every child's (`outbox_metrics`).
registry = CollectorRegistry()
LATENCY = Histogram(
    "starpulse_event_outbox_publish_seconds",
    "Seconds from an event's commit to the stream's ack",
    ["child"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
    registry=registry,
)
