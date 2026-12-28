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

from starpulse.bridge.following.intake import Intake, subject
from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.outbox.stream import Rejected, Unavailable
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.harness.adapters.inbound.telemetry import TelemetryLog, redactor, signals
from starpulse.harness.adapters.outbound import step_seconds
from starpulse.harness.model.analytics import Analytics
from starpulse.harness.model.claude_code_config import ClaudeCode
from starpulse.history.adapters.outbound.session_ledger import SessionLedger
from starpulse.intake.declaration import Kept
from starpulse.intake.receiving import envelope
from starpulse.intake.receiving.consume import dead_letters
from starpulse.intake.receiving.core import consume
from starpulse.intake.receiving.metrics import Metrics
from starpulse.intake.receiving.port import Delivery, Event, PermanentError, Refusal, RetryPolicy

__all__ = ["NAME", "OtelAdapter", "fold", "publisher", "start"]

logger = logging.getLogger(__name__)

NAME = "otel"
LOGS = "logs"
ENDED = "ended"
#: A locked store is retried every 30 s for an hour before an export is dead-lettered, which keeps it 30 days.
RETRY = RetryPolicy(attempts=120, delay_s=30.0)


_RECORD = "resourceLogs.scopeLogs.logRecords.attributes"
_RESOURCE = "resourceLogs.resource.attributes"
#: The attributes of a log record a fold reads (`telemetry.signals`), each with what it reads it for. The eval attribute
#: the instance names (`analytics.eval_attribute`) is kept beside them, on a record and on a resource.
_RECORD_READS = {
    "event.name": "the kind of record: every signal",
    "event.timestamp": "the signal's time and its key",
    "event.sequence": "the signal's key",
    "session.id": "the session the signal belongs to",
    "prompt.id": "the turn a signal belongs to, and a hook's turn",
    "prompt": "the prompt's origin and intent label: only the label is stored",
    "command_name": "the prompt's slash command",
    "query_source": "a request's and a reply's origin",
    "model": "a request's model",
    "effort": "a request's effort",
    "agent.name": "a request's agent",
    "agent_id": "a request's agent id",
    "duration_ms": "a request's and a tool call's seconds",
    "input_tokens": "a request's spend",
    "output_tokens": "a request's spend",
    "cache_read_tokens": "a request's spend",
    "cache_creation_tokens": "a request's spend",
    "cost_usd": "a request's cost",
    "tool_name": "a tool call's name and its shell test",
    "decision": "a tool decision's verdict",
    "source": "a tool decision's source",
    "success": "a tool result's verdict",
    "tool_input": "a tool call's reads, writes and activities, and a shell command's stored hash or redacted text",
    "tool_parameters": "a shell command's untruncated text and an MCP call's tool name",
    "hook_name": "a hook's name",
    "total_duration_ms": "a hook's seconds",
    "skill.name": "a skill's activation",
    "response": "a reply's asks mark: only the mark is stored",
    "trigger": "a compaction's trigger",
    "vcs.ref.head.name": "the signal's branch",
}
_RESOURCE_READS = {
    "vcs.ref.head.name": "the signal's branch",
    "claude_code.entrypoint": "the signal's entrypoint",
}


def keeps_of(eval_attribute: str = "") -> dict[str, Kept]:
    """The adapter's declaration for an instance whose analytics name `eval_attribute` as the eval run's stamp."""
    stamp = {eval_attribute: "the eval run's purpose"} if eval_attribute else {}
    record, resource = {**_RECORD_READS, **stamp}, {**_RESOURCE_READS, **stamp}
    return {
        LOGS: {
            **{f"{_RECORD}[{key}]": reader for key, reader in record.items()},
            **{f"{_RESOURCE}[{key}]": reader for key, reader in resource.items()},
        },
        ENDED: {"session": "the session the ledger closes"},
    }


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
        self.keeps = keeps_of(analytics.eval_attribute if analytics else "")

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


def publisher(url: str, eval_attribute: str = "") -> tuple[Callable[[bytes], None], Callable[[str], None]]:
    """The receiver's side of the stream at `url`: create the `session-ledger` consumer, so nothing published is dropped,
    and return the publisher of a decoded export and of a session a halt ended. Raises `Unavailable` when the server does
    not answer; the export publisher also raises it, and `Rejected` for an export over the server's message limit."""
    intake = Intake(url)
    intake.enable(NAME, OtelAdapter.consumers)
    keeps = keeps_of(eval_attribute)

    def publish(delivery: Delivery, body: bytes) -> None:
        event = envelope.encode(NAME, delivery, body, keeps[delivery.type])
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
