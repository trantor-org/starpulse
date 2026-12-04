"""`starpulse_bridge_published_total{entity,event}`: messages the bridge published, relayed to `/metrics`.

The bridge runs in the `contexts` child and the Page API serves `/metrics`, so the bridge keeps its exposition in the
event log's state and the Page API reads it back. A restart resets the counter; Prometheus reads that as a counter reset.
"""

import logging
from collections.abc import Callable

from prometheus_client import CollectorRegistry, Counter, generate_latest

from starpulse.event_log.event_log import EventLog
from starpulse.event_log.kept_text import kept_text

logger = logging.getLogger(__name__)

STATE = "bridge.metrics"


class Published:
    def __init__(self, log: EventLog) -> None:
        self._log = log
        self._counted = False
        self._registry = CollectorRegistry()
        self._counter = Counter(
            "starpulse_bridge_published",
            "Messages the bridge published to NATS, by subject entity and event",
            ["entity", "event"],
            registry=self._registry,
        )

    def count(self, subject: str) -> None:
        """Count one message on `starpulse.<board>.<entity>.<id>.<event>`; `keep` writes the exposition."""
        # a pull request's check subject has a sixth token, so the labels are not read from the end
        parts = subject.split(".")
        self._counter.labels(parts[2], parts[4]).inc()
        self._counted = True

    def keep(self) -> None:
        """Keep the exposition for the Page API: one write per batch of entries, not per entry, so a backlog behind a
        contended database does not hold the bridge from a later entry such as a task's move to Done. A batch that
        counted nothing changed no exposition, so it writes nothing."""
        if not self._counted:
            return
        try:
            self._log.put_state(STATE, generate_latest(self._registry).decode())
            self._counted = False
        except Exception:
            logger.warning("bridge: the metrics were not kept", exc_info=True)


def metrics_of(log: EventLog) -> Callable[[], str]:
    """The bridge's metrics text as last kept; empty before it published or when the log cannot be read."""
    return kept_text(log, STATE)
