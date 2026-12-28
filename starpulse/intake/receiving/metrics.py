"""The standard per-adapter series: what the receiver answered and what each consumer did with each message.

The receiver and the consumers run in one process, so one registry holds both; a restart resets the counters, which
Prometheus reads as a counter reset. Consumer lag is `bridge.publishing.metrics.ConsumerLag`'s, read from the server.
"""

from prometheus_client import Counter, generate_latest

from starpulse.event_log.metrics import series

__all__ = ["Metrics"]


class Metrics:
    def __init__(self) -> None:
        self._registry = series.registry("intake")
        self._requests = Counter(
            "starpulse_intake_requests",
            "POSTs to an adapter's route, by verdict",
            ["adapter", "verdict"],
            registry=self._registry,
        )
        self._applied = Counter(
            "starpulse_intake_applied",
            "Messages a consumer took, by outcome: applied, retried, halted or dead",
            ["adapter", "consumer", "outcome"],
            registry=self._registry,
        )

    def request(self, adapter: str, verdict: str) -> None:
        self._requests.labels(adapter, verdict).inc()

    def applied(self, adapter: str, consumer: str, outcome: str) -> None:
        self._applied.labels(adapter, consumer, outcome).inc()

    def exposition(self) -> str:
        return generate_latest(self._registry).decode()
