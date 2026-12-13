"""How long each log follower has trailed the log, for `/metrics`: `starpulse_follower_lag_seconds{follower}`.

A durable reader (`readers.DURABLE`) acks what it
handled, so its lag is the age of the oldest entry its consumer has not acked. The holder-idle follower keeps no
consumer: it marks in the log's state the moment it began to trail and clears the mark when it caught up, and the Page
API reads the age of the mark. A mark is written on a change only, never per entry.
"""

import logging
import time
from collections.abc import Callable, Mapping

from prometheus_client import CollectorRegistry, Gauge, generate_latest

from starpulse.event_log import readers
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.kept_text import kept_state
from starpulse.event_log.stream import Lag

STATE = "follower.lag"
BRIDGE = "bridge"
HOLDER_IDLE = "holder_idle"
MARKED = (HOLDER_IDLE,)

#: How old an entry is when a follower handles it for the follower to count as trailing.
GRACE = 60.0

logger = logging.getLogger(__name__)


class Behind:
    """One follower's mark: since when it has trailed the log, kept in the log's state while it does."""

    def __init__(self, log: EventLog, follower: str, clock: Callable[[], float] = time.time) -> None:
        self._log, self._follower, self._clock = log, follower, clock
        self._since: float | None = None
        self._kept = False  # whether this process wrote the mark: one a stopped process left is still in the log

    def since(self, at: float) -> None:
        """Mark the follower as trailing since `at`, unless it already is."""
        if self._since is None:
            self._keep(at)

    def at_head(self) -> None:
        if self._since is not None or not self._kept:
            self._keep(None)

    def handled(self, appended: float) -> None:
        """Note an entry appended at `appended` that the follower now handles: an old one means it trails."""
        if self._clock() - appended > GRACE:
            self.since(appended)
        else:
            self.at_head()

    def _keep(self, since: float | None) -> None:
        try:
            self._log.put_state_entry(STATE, self._follower, since)
        except Exception:
            logger.warning("follower lag: the mark of %s was not kept", self._follower, exc_info=True)
        else:
            self._since, self._kept = since, True


def metrics_of(
    log: EventLog, clock: Callable[[], float] = time.time, others: Mapping[str, Callable[[], Lag]] | None = None
) -> Callable[[], str]:
    """`starpulse_follower_lag_seconds{follower}`: seconds the oldest entry each durable reader's consumer has not acked
    has waited, the same of each of `others` (a reader of another stream), and the age of each marked follower's mark;
    0 when caught up. Empty text when a stream cannot be read."""
    marks = kept_state(log, STATE)

    def read() -> str:
        registry = CollectorRegistry()
        lag = Gauge(
            "starpulse_follower_lag_seconds",
            "Seconds a log follower has trailed the log, by follower",
            ["follower"],
            registry=registry,
        )
        now = clock()
        try:
            for reader in readers.DURABLE:
                lag.labels(reader).set(log.stream.lag(reader).oldest_age if log.stream else 0.0)
            for reader, read_lag in (others or {}).items():
                lag.labels(reader).set(read_lag().oldest_age)
        except Exception:
            logger.warning("follower lag was not read", exc_info=True)
            return ""
        kept = marks()
        for follower in MARKED:
            since = kept.get(follower)
            lag.labels(follower).set(0.0 if since is None else max(now - since, 0.0))
        return generate_latest(registry).decode()

    return read
