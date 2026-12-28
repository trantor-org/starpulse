"""The bridge's series: the messages it published and the ones a consumer gave up on, both counted, and the consumers' lag.

The bridge runs in the `contexts` child, which serves the counters (`event_log.metrics.series`). The consumers' lag is
read at each scrape of the `contexts` worker's `/metrics`, so the bridge answers it over that request (`bridge.following.requests`).
"""

import json
import logging
from collections.abc import Callable, Sequence
from typing import Protocol

from prometheus_client import CollectorRegistry, Counter, generate_latest
from prometheus_client.core import GaugeMetricFamily

from starpulse.event_log.metrics import series
from starpulse.event_log.outbox.stream import Lag, Unavailable

logger = logging.getLogger(__name__)


class Published:
    def __init__(self) -> None:
        self._registry = series.registry("bridge_published")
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


def given_up_subject(stream: str) -> str:
    """The core subject the server announces on when a consumer of `stream` fails a message until its last delivery."""
    return f"$JS.EVENT.ADVISORY.CONSUMER.MAX_DELIVERIES.{stream}.*"


class GivenUp:
    """`starpulse_bridge_given_up_total{stream,consumer}`: messages a durable consumer failed until its last delivery."""

    def __init__(self) -> None:
        self._counter = Counter(
            "starpulse_bridge_given_up",
            "Messages a consumer failed until its last delivery, so it never handles them",
            ["stream", "consumer"],
            registry=series.registry("bridge_given_up"),
        )

    def count(self, advisory: bytes) -> None:
        """Count and log the message one max-deliveries `advisory` of the server names."""
        body = json.loads(advisory)
        stream, consumer = body["stream"], body["consumer"]
        logger.error(
            "bridge: %s gave up on %s sequence %s after %s deliveries",
            consumer,
            stream,
            body["stream_seq"],
            body["deliveries"],
        )
        self._counter.labels(stream, consumer).inc()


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
