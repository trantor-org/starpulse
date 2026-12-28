"""An adapter's consumers: each pulls one message at a time from its durable consumer, applies it, and acks it after.

The ack comes only once `apply` returned, which is after the adapter committed, so a crash redelivers rather than loses
and the adapter's upserts absorb the repeat. A failed apply is delivered again after the adapter's `retry.delay_s`;
at `retry.attempts` deliveries, or at once for `PermanentError` or a message that is no CloudEvent, the message is published
to the `intake-dead` stream (kept 30 days, limits retention) and then acked, so one message that never applies does not
hold back those behind it. A dead letter whose publish fails is delivered again.
"""

import logging
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from nats.errors import TimeoutError as NatsTimeout
from nats.js.api import RetentionPolicy, StorageType, StreamConfig
from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import GaugeMetricFamily
from sqlalchemy import Engine

from starpulse.bridge.following.durable import JetStreamStream
from starpulse.bridge.following.intake import STREAM
from starpulse.bridge.publishing.publisher import Publisher
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.wakes.wake import RETRY_DELAY, StopEvent
from starpulse.intake.receiving import envelope
from starpulse.intake.receiving.metrics import Metrics
from starpulse.intake.receiving.port import Adapter, Halted, PermanentError

__all__ = ["DEAD_STREAM", "Consumer", "dead_letter_metrics", "dead_letters"]

log = logging.getLogger("starpulse.intake")
DEAD_STREAM = "intake-dead"
_DEAD_AGE_S = 30 * 24 * 3600.0


def dead_letters(url: str) -> Publisher:
    """The stream a message that never applies is kept on, as `dead.<adapter>.<type>`, for an operator to read."""
    config = StreamConfig(
        name=DEAD_STREAM,
        subjects=["dead.>"],
        retention=RetentionPolicy.LIMITS,
        storage=StorageType.FILE,
        max_age=_DEAD_AGE_S,
    )
    return Publisher(url, DEAD_STREAM, ["dead.>"], config=config)


class _DeadLetters:
    def __init__(self, stream: Publisher) -> None:
        self._stream = stream

    def collect(self) -> list[GaugeMetricFamily]:
        try:
            info = self._stream.run(lambda js: js.stream_info(DEAD_STREAM))
        except Unavailable:
            return []
        return [
            GaugeMetricFamily(
                "starpulse_intake_dead_letters", "Messages the intake-dead stream holds", value=info.state.messages
            )
        ]


def dead_letter_metrics(url: str) -> Callable[[], str]:
    """`starpulse_intake_dead_letters`, read from the server at each scrape; no series while the server does not answer."""
    registry = CollectorRegistry()
    registry.register(_DeadLetters(dead_letters(url)))
    return lambda: generate_latest(registry).decode()


class Consumer:
    """One durable consumer of `adapter`, on a connection of its own: a pull waits on the server for a message, and a
    publish sharing its connection would wait with it."""

    def __init__(
        self, intake: JetStreamStream, dead: Publisher, adapter: Adapter, name: str, store: Engine, metrics: Metrics
    ) -> None:
        self._intake, self._dead, self._adapter, self._name = intake, dead, adapter, name
        self._store, self._metrics = store, metrics
        self._durable = f"{adapter.name}-{name}"
        self._bound: tuple[Any, Any] | None = None
        self._halted = False

    async def _pull(self, js: Any, wait: float) -> Any:
        if self._bound is None or self._bound[0] is not js:
            self._bound = (js, await js.pull_subscribe_bind(self._durable, STREAM))
        with suppress(NatsTimeout):
            return (await self._bound[1].fetch(1, timeout=wait))[0]
        return None

    def step(self, wait: float) -> bool:
        """Take at most one message, waiting up to `wait` seconds for it; whether there was one. Raises `Unavailable`."""
        message = self._intake.run(lambda js: self._pull(js, wait))
        if message is None:
            return False
        outcome = self._apply(message)
        self._metrics.applied(self._adapter.name, self._name, outcome)
        if outcome in ("retried", "halted"):
            delay = self._adapter.retry.delay_s if outcome == "retried" else None
            self._intake.run(lambda _js: message.nak(delay=delay))
        else:
            self._intake.run(lambda _js: message.ack_sync())
        return True

    def _apply(self, message: Any) -> str:
        try:
            event = envelope.decode(message.data)
        except (ValueError, KeyError) as exc:
            return self._dead_letter(message, f"not a CloudEvent: {exc}")
        try:
            self._adapter.apply(self._name, event._replace(attempt=message.metadata.num_delivered), self._store)
        except Halted:
            self._halted = True
            return "halted"
        except PermanentError as exc:
            return self._dead_letter(message, str(exc), event.id)
        except Exception as exc:
            exhausted = message.metadata.num_delivered >= self._adapter.retry.attempts
            # A bare LookupError is an adapter's "not there yet"; its subclasses (KeyError) are faults.
            if type(exc) is LookupError and not exhausted:
                log.info("intake: %s/%s will retry %s: %s", self._adapter.name, self._name, event.id, exc)
            else:
                log.exception("intake: %s/%s failed applying %s", self._adapter.name, self._name, event.id)
            if exhausted:
                return self._dead_letter(message, f"{type(exc).__name__}: {exc}", event.id)
            return "retried"
        return "applied"

    def _dead_letter(self, message: Any, reason: str, event_id: str = "") -> str:
        headers = {"Starpulse-Consumer": self._durable, "Starpulse-Error": reason[:500].replace("\n", " ")}
        subject = message.subject.replace("intake.", "dead.", 1)
        try:
            self._dead.publish(subject, message.data, f"{self._durable}/{message.metadata.sequence.stream}", headers)
        except Unavailable:
            log.exception("intake: dead letter %s of %s was not kept", event_id, self._durable)
            return "retried"
        log.error("intake: %s gave up on %s: %s", self._durable, event_id or "a message", reason)
        return "dead"

    def run(self, stop: StopEvent) -> None:
        """Apply messages until `stop` is set or an apply halted, waiting for a server that is down. A halted apply means the
        process is stopping, and the nak it returns the message with counts as a delivery: pulling it again before `stop` is set
        would spend the message's `retry.attempts` in seconds and dead-letter it."""
        while not stop.is_set() and not self._halted:
            try:
                self.step(1.0)
            except Unavailable as exc:
                log.warning("intake: %s cannot reach the stream, retrying: %s", self._durable, exc)
                # adr-exempt: retry
                stop.wait(RETRY_DELAY)
