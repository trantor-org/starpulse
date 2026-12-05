"""`starpulse_bridge_published_total{entity,event}`: messages the bridge published.

The bridge runs in the `contexts` child and the Page API serves `/metrics`, so the bridge answers the Page API's request
with its own registry (`bridge.requests`) and nothing is kept in the event log. A restart resets the counter; Prometheus
reads that as a counter reset.
"""

from prometheus_client import CollectorRegistry, Counter, generate_latest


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
