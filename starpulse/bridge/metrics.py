"""`starpulse_bridge_published_total{entity,event}`: messages the bridge published.

The bridge runs in the `contexts` child and the Page API serves `/metrics`: under `serve` prometheus_client keeps the
counter in multiprocess mode, which the Page API sums. The consumers' lag is read at each scrape, so the bridge answers it
over the Page API's request (`bridge.requests`).
"""

from collections.abc import Callable, Sequence
from typing import Protocol

from prometheus_client import CollectorRegistry, Counter, generate_latest
from prometheus_client.core import GaugeMetricFamily

from starpulse.event_log.stream import Lag, Unavailable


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


class Lagged(Protocol):
    def lag(self, consumer: str) -> Lag: ...


class ConsumerLag:
    """`starpulse_<kind>_consumer_pending{stream,consumer}` (kind `jetstream` unless named) and `..._oldest_pending_seconds`: what each consumer a
    source names, by its stream name, has not acked. One collector holds every source, so the text carries each series header once.

    Read from the server at each scrape; a source whose server does not answer leaves its series out of that scrape.
    """

    def __init__(self, *sources: tuple[str, Lagged, Callable[[], Sequence[str]]], kind: str = "jetstream") -> None:
        self._sources, self._kind = sources, kind

    def exposition(self) -> str:
        registry = CollectorRegistry()
        registry.register(self)
        return generate_latest(registry).decode()

    def collect(self) -> list[GaugeMetricFamily]:
        labels = ["stream", "consumer"]
        pending = GaugeMetricFamily(
            f"starpulse_{self._kind}_consumer_pending", "Messages the consumer has not acked", labels=labels
        )
        oldest = GaugeMetricFamily(
            f"starpulse_{self._kind}_consumer_oldest_pending_seconds",
            "Age of the oldest message the consumer has not acked",
            labels=labels,
        )
        for name, stream, consumers in self._sources:
            try:
                for consumer in consumers():
                    lag = stream.lag(consumer)
                    pending.add_metric([name, consumer], lag.pending)
                    oldest.add_metric([name, consumer], lag.oldest_age)
            except Unavailable:
                continue
        return [pending, oldest]
