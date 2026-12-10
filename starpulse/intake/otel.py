"""The OTel intake adapter: each `/v1/logs` export is published to `intake.otel.logs` and folded into the session ledger
from there.

The OTLP receiver answers 200 only once the stream acked the export (503 while it cannot), and the `session-ledger`
consumer acks it after its fold committed, so a store lock or a VACUUM delays the folds and drops no export.
"""

import hashlib
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from sqlalchemy import Engine, Table

from starpulse.bridge.intake import Intake, subject
from starpulse.contracts.analytics import Analytics
from starpulse.event_log.event_log import EventLog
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

__all__ = ["NAME", "OtelAdapter", "exports", "start"]

NAME = "otel"
LOGS = "logs"
#: A locked store is retried every 30 s for an hour before an export is dead-lettered, which keeps it 30 days.
RETRY = RetryPolicy(attempts=120, delay_s=30.0)


def delivery_of(body: bytes) -> Delivery:
    """The delivery of a decoded export: its digest is its id, so a harness retry of one the stream already holds is a no-op."""
    return Delivery(id=hashlib.sha256(body).hexdigest(), type=LOGS)


class OtelAdapter:
    """The adapter port's `otel`: no route of the shared receiver (the OTLP receiver publishes) and no table of its own."""

    name = NAME
    consumers: Mapping[str, Sequence[str]] = {"session-ledger": [LOGS]}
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
        """Fold the export's signals into the session ledger. A store error propagates, so the export is delivered again."""
        try:
            found = signals(event.data, self._redact, analytics=self._analytics)
        except Exception as exc:
            raise PermanentError(f"unreadable export: {type(exc).__name__}: {exc}") from exc
        TelemetryLog(self._ledger).publish(found)
        step_seconds.observe(found)


def start(url: str, adapter: OtelAdapter, store: Engine, stop: StopEvent) -> Callable[[bytes], None]:
    """Enable the adapter's consumer on the intake stream at `url`, run it on a thread until `stop`, and return the
    publisher of a decoded export. Raises `Unavailable` when the server does not answer, `Rejected` from the publisher
    for an export over the server's message limit."""
    intake = Intake(url)
    consume(url, intake, adapter, store, dead_letters(url), Metrics(), stop)

    def export(body: bytes) -> None:
        delivery = delivery_of(body)
        intake.publish(subject(NAME, LOGS), envelope.encode(NAME, delivery, body, "application/json"), delivery.id)

    return export


def exports(
    settings: ClaudeCode, config: Any, log: EventLog, stop: StopEvent, ledger: SessionLedger
) -> Callable[[bytes], None]:
    """`start` on the NATS server `config` names, folding with `settings`' redactor and `config`'s analytics. Raises
    `ValueError` for a redactor that cannot be loaded."""
    redact = redactor(settings.redactor) if settings.redactor else None
    adapter = OtelAdapter(ledger, redact, config.analytics)
    return start(f"nats://127.0.0.1:{config.bridge.port}", adapter, log.engine, stop)
