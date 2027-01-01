"""The session intake adapter: each report a session makes of itself is published to `intake.session.report`, and becomes
an event of the harness machine from there.

The API (`publisher`) answers 202 only once the stream acked the report, and the `harness` consumer (`SessionAdapter`, in
the `contexts` worker) acks it after the event is in the log, so a report made while the store is locked or that worker is
down is applied late, never lost. The reports are those on the NATS server of the instance's own `[bridge] port`: two
instances on one server share one consumer, so each report is applied once, by either, and an instance with a store of
its own needs a server of its own.
"""

import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, Table

from starpulse.bridge.following.intake import Intake, subject
from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.contracts.values.store_values import SessionReport, SessionState
from starpulse.event_log.log import events as machine_events
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.harness.model.harness import HARNESS, ended_id
from starpulse.intake.declaration import Kept
from starpulse.intake.receiving import envelope
from starpulse.intake.receiving.port import Delivery, Event, PermanentError, Refusal, RetryPolicy

__all__ = ["HALT_CHECK", "NAME", "SessionAdapter", "publisher"]

logger = logging.getLogger(__name__)

NAME = "session"
REPORT = "report"
#: The report of a Claude Code turn end whose halt the receiver could not read. It settles nothing, and only the receiver
#: publishes it: no API or command takes it.
HALT_CHECK = "halt_check"
#: A locked store is retried every 30 s for an hour before a report is dead-lettered.
RETRY = RetryPolicy(attempts=120, delay_s=30.0)
#: Two unblocked settle reports this close, with nothing reported between, are one turn end: Cursor posts some twice,
#: 0.9 to 2 s apart, and turn ends it reports no prompt for are 6 s apart or more.
SAME_TURN_END_S = 5.0
#: The harness event each report is, and what it says beside its session. An active session's turn may be over while a job
#: it started runs on, which the machine says as a settle that waits on that job.
_EVENTS: Mapping[str, tuple[str, Mapping[str, Any]]] = {
    SessionReport.OPENED: ("SESSION_STARTED", {}),
    SessionReport.ACTIVE: ("SESSION_SETTLED", {"background_tasks": [{"status": "running"}]}),
    SessionReport.SETTLED: ("SESSION_SETTLED", {"background_tasks": []}),
    SessionReport.ENDED: ("SESSION_ENDED", {}),
}


class SessionAdapter:
    """The adapter port's `session`: no `/ingest` route (the API publishes, `publisher`) and no table of its own.

    `bound` names the harness and the task of a session, `halted` the moment a harness's session halted for good when its
    last turn is one: a turn that ends in a halt ends the session, and `closed` is told so. `started` is told of each
    session that reported a start, with its task and the time."""

    name = NAME
    consumers: Mapping[str, Sequence[str]] = {"harness": [REPORT]}
    tables: Sequence[Table] = ()
    keys: Mapping[str, Sequence[str]] = {}
    retry = RETRY
    keeps: Mapping[str, Kept] = {
        REPORT: {
            "session": "the session the event is of",
            "event": "the harness event the report is, or halt_check",
            "at": "the event's time",
            "blocked": "whether a hook kept the turn a settle ends going",
        }
    }

    def __init__(
        self,
        log: EventLog,
        bound: Callable[[str], tuple[str, str | None]],
        halted: Callable[[str, str], float | None],
        closed: Callable[[str, str], None],
        started: Callable[[str, str | None, float], None] = lambda _session, _task, _at: None,
    ) -> None:
        self._log, self._bound, self._halted, self._closed = log, bound, halted, closed
        self._started = started

    def verify(self, header: Callable[[str], str | None], body: bytes) -> Delivery | Refusal:
        return Refusal(404, "no_route")

    def apply(self, consumer: str, event: Event, store: Engine) -> None:
        """Append the harness event the report is, keyed by the session's task, else by the session, and end a session
        whose settle, or `HALT_CHECK`, finds it halted. A log that refuses an event, or a halt that cannot be read,
        raises, so the report is delivered again; a repeat of one already placed moves nothing."""
        try:
            session, said = event.data["session"], event.data["event"]
            halt_check = said == HALT_CHECK  # a settle that appends nothing, and only looks for the halt
            name, extra = ("SESSION_SETTLED", {}) if halt_check else _EVENTS[said]
            # a time ahead of this clock would outrank the session's next events until the clock reached it
            at = min(float(event.data["at"]), time.time())
            if name == "SESSION_SETTLED":
                extra = {**extra, "blocked": event.data.get("blocked") is True}
        except (KeyError, TypeError, ValueError) as exc:
            raise PermanentError(f"unreadable report: {type(exc).__name__}: {exc}") from exc
        harness, task = self._bound(session)
        if halt_check:  # the Claude Code receiver's, so of its harness even where no task is bound to the session
            harness = CLAUDE_CODE

        def append(name: str, event_id: str, data: Mapping[str, Any]) -> None:
            if (
                machine_events.publish(
                    HARNESS.name,
                    name,
                    actor=harness,
                    task=task,
                    run=None if task else session,
                    now=at,
                    event_id=event_id,
                    data={"session": session, **data},
                    log=self._log,
                )
                is None
            ):
                raise RuntimeError(f"the log refused {name} of session {session}")

        # the receipt `docs/cli.md` documents: a reader joins it to a hook's lost line by session and time
        logger.info("session report: session=%s at=%s event=%s", session, event.data["at"], event.data["event"])
        # a repeat appends nothing and still looks for the halt: the report may be a retry that failed after its append
        repeat = said == SessionReport.SETTLED and not extra["blocked"] and _just_settled(store, session, at)
        if name == "SESSION_STARTED":  # ahead of the event, so its reader finds the prompt's lines taken
            self._started(session, task, at)
        if not (halt_check or repeat):
            append(name, event.id, extra)
        if name != "SESSION_SETTLED" or (halt := self._halted(harness, session)) is None or halt > at:
            return  # a settle older than the halt is another turn's
        append("SESSION_ENDED", ended_id(session, f"halt-{halt}"), {})
        self._closed(harness, session)


def _just_settled(store: Engine, session: str, at: float) -> bool:
    if (found := session_tasks.session_row(store, session)) is None:
        return False
    _, row = found
    return row.state == SessionState.SETTLED and abs(at - row.settled_on.timestamp()) < SAME_TURN_END_S


def publisher(url: str) -> Callable[[str, str, datetime, bool], None]:
    """The publisher of a session's report, its event, time and whether it was blocked, to the stream at `url`. Its first report creates the
    consumer, so none is dropped before a worker runs. It raises `Unavailable` when the server does not answer."""
    intake = Intake(url)
    ready = False

    def report(session: str, event: str, at: datetime, blocked: bool) -> None:
        nonlocal ready
        if not ready:
            intake.enable(NAME, SessionAdapter.consumers)
            ready = True
        body = json.dumps({"session": session, "event": event, "at": at.timestamp(), "blocked": blocked}).encode()
        delivery = Delivery(id=hashlib.sha256(body).hexdigest(), type=REPORT)  # a report sent again is a no-op
        intake.publish(
            subject(NAME, REPORT), envelope.encode(NAME, delivery, body, SessionAdapter.keeps[REPORT]), delivery.id
        )

    return report
