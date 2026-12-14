"""The OTel intake adapter: each `/v1/logs` export is published to `intake.otel.logs` and folded into the session ledger
from there.

The receiver (`publisher`) answers 200 only once the stream acked the export (503 while it cannot), and the
`session-ledger` consumer (`fold`, in the process that owns the ledger) acks it after its fold committed, so a store lock or
a VACUUM delays the folds and drops no export. A session a terminal halt ended is closed there too, from
`intake.otel.ended`.
"""

import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from sqlalchemy import Engine, Table

from starpulse.bridge.intake import Intake, subject
from starpulse.contracts.analytics import Analytics
from starpulse.contracts.signals import CLAUDE_CODE
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.stream import Rejected, Unavailable
from starpulse.event_log.wake import StopEvent
from starpulse.flow_metrics.adapters.outbound.session_ledger import SessionLedger
from starpulse.harness_telemetry.adapters.inbound.telemetry import TelemetryLog, redactor, signals
from starpulse.harness_telemetry.adapters.outbound import step_seconds
from starpulse.harness_telemetry.model.claude_code_config import ClaudeCode
from starpulse.intake import envelope
from starpulse.intake.consume import dead_letters
from starpulse.intake.core import consume
from starpulse.intake.metrics import Metrics
from starpulse.intake.port import Delivery, Event, PermanentError, Refusal, RetryPolicy

__all__ = ["NAME", "OtelAdapter", "fold", "publisher", "start"]

logger = logging.getLogger(__name__)

NAME = "otel"
LOGS = "logs"
ENDED = "ended"
#: A locked store is retried every 30 s for an hour before an export is dead-lettered, which keeps it 30 days.
RETRY = RetryPolicy(attempts=120, delay_s=30.0)


def delivery_of(body: bytes) -> Delivery:
    """The delivery of a decoded export: its digest is its id, so a harness retry of one the stream already holds is a no-op."""
    return Delivery(id=hashlib.sha256(body).hexdigest(), type=LOGS)


class OtelAdapter:
    """The adapter port's `otel`: no `/ingest` route (the receiver's OTLP route publishes, `publisher`) and no table of
    its own."""

    name = NAME
    consumers: Mapping[str, Sequence[str]] = {"session-ledger": [LOGS, ENDED]}
    tables: Sequence[Table] = ()
    keys: Mapping[str, Sequence[str]] = {}

    def __init__(
        self,
        ledger: SessionLedger,
        redact: Callable[[str], str] | None = None,
        analytics: Analytics | None = None,
        retry: RetryPolicy = RETRY,
    ) -> None:
        self._ledger, self._redact, self._analytics, self.retry = ledger, redact, analytics, retry

    def verify(self, header: Callable[[str], str | None], body: bytes) -> Delivery | Refusal:
        return delivery_of(body)

    def apply(self, consumer: str, event: Event, store: Engine) -> None:
        """Fold the export's signals into the session ledger, or close the session a halt ended. A store error
        propagates, so the message is delivered again."""
        if event.type == ENDED:
            TelemetryLog(self._ledger).close(CLAUDE_CODE, str(event.data["session"]))
        else:
            try:
                found = signals(event.data, self._redact, analytics=self._analytics)
            except Exception as exc:
                raise PermanentError(f"unreadable export: {type(exc).__name__}: {exc}") from exc
            TelemetryLog(self._ledger).publish(found)
            step_seconds.observe(found)


def publisher(url: str) -> tuple[Callable[[bytes], None], Callable[[str], None]]:
    """The receiver's side of the stream at `url`: create the `session-ledger` consumer, so nothing published is dropped,
    and return the publisher of a decoded export and of a session a halt ended. Raises `Unavailable` when the server does
    not answer; the export publisher also raises it, and `Rejected` for an export over the server's message limit."""
    intake = Intake(url)
    intake.enable(NAME, OtelAdapter.consumers)

    def publish(delivery: Delivery, body: bytes) -> None:
        event = envelope.encode(NAME, delivery, body, "application/json")
        intake.publish(subject(NAME, delivery.type), event, delivery.id)

    def export(body: bytes) -> None:
        publish(delivery_of(body), body)

    def end(session: str) -> None:
        try:  # fails open, as the close itself does: the hook that ended the turn is answered either way
            publish(
                Delivery(id=f"{ENDED}-{session}-{time.time()}", type=ENDED), json.dumps({"session": session}).encode()
            )
        except Unavailable, Rejected:
            logger.warning("the close of session %s was not published", session, exc_info=True)

    return export, end


def start(url: str, adapter: OtelAdapter, store: Engine, stop: StopEvent) -> None:
    """Enable the adapter's consumer on the intake stream at `url` and run it on a thread until `stop`. Raises
    `Unavailable` when the server does not answer."""
    consume(url, Intake(url), adapter, store, dead_letters(url), Metrics(), stop)


def fold(settings: ClaudeCode, config: Any, log: EventLog, stop: StopEvent, ledger: SessionLedger) -> None:
    """`start` on the NATS server `config` names, folding with `settings`' redactor and `config`'s analytics. Raises
    `ValueError` for a redactor that cannot be loaded."""
    redact = redactor(settings.redactor) if settings.redactor else None
    adapter = OtelAdapter(ledger, redact, config.analytics)
    start(f"nats://127.0.0.1:{config.bridge.port}", adapter, log.engine, stop)
