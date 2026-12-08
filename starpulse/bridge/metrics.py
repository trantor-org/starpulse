"""`starpulse_bridge_published_total{entity,event}`: messages the bridge published.

The bridge runs in the `contexts` child and the Page API serves `/metrics`, so the bridge answers the Page API's request
with its own registry (`bridge.requests`) and nothing is kept in the event log. A restart resets the counter; Prometheus
reads that as a counter reset.
"""

from prometheus_client import CollectorRegistry, Counter, generate_latest
from prometheus_client.core import GaugeMetricFamily

from starpulse.event_log.stream import Stream, Unavailable


class Published:
    def __init__(self) -> None:
        self._registry = CollectorRegistry()
        self._counter = Counter(
            "starpulse_bridge_published",
            "Messages the bridge published to NATS, by subject entity and event",
            ["entity", "event"],
            registry=self._registry,
        )

    def count(self, subject: str) -> None:
        """Count one message on `starpulse.<board>.<entity>.<id>.<event>`."""
        # a pull request's check subject has a sixth token, so the labels are not read from the end
        parts = subject.split(".")
        self._counter.labels(parts[2], parts[4]).inc()

    def exposition(self) -> str:
        return generate_latest(self._registry).decode()


class ConsumerLag:
    """`starpulse_jetstream_consumer_pending{stream,consumer}` and `..._oldest_pending_seconds`: what each consumer of `stream` has not acked.

    Read from the server at each scrape; a server that does not answer leaves the series out of that scrape.
    """

    def __init__(self, name: str, stream: Stream) -> None:
        self._name, self._stream = name, stream

    def exposition(self) -> str:
        registry = CollectorRegistry()
        registry.register(self)
        return generate_latest(registry).decode()

    def collect(self) -> list[GaugeMetricFamily]:
        labels = ["stream", "consumer"]
        pending = GaugeMetricFamily(
            "starpulse_jetstream_consumer_pending", "Messages the consumer has not acked", labels=labels
        )
        oldest = GaugeMetricFamily(
            "starpulse_jetstream_consumer_oldest_pending_seconds",
            "Age of the oldest message the consumer has not acked",
            labels=labels,
        )
        try:
            for consumer in self._stream.consumers():
                lag = self._stream.lag(consumer)
                pending.add_metric([self._name, consumer], lag.pending)
                oldest.add_metric([self._name, consumer], lag.oldest_age)
        except Unavailable:
            return []
        return [pending, oldest]
