"""The consumer that puts each session's report in the event log (`intake.telemetry.session`), as the `contexts` worker runs it."""

import functools
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from starpulse.bridge.following.intake import Intake
from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.event_log.asks import prompted
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.sessions import claude_sessions
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.harness.adapters.inbound.telemetry import telemetry_log
from starpulse.history.adapters.outbound.session_ledger import SessionLedger
from starpulse.intake.receiving.consume import dead_letters
from starpulse.intake.receiving.core import consume
from starpulse.intake.receiving.metrics import Metrics
from starpulse.intake.telemetry import session as session_intake
from starpulse.runtime.collaborators import buckets
from starpulse.runtime.sessions import reopen as session_reopen
from starpulse.sessions.adapters.outbound import transcript_records
from starpulse.sessions.ports.multiplexer import MultiplexerError

logger = logging.getLogger(__name__)


def transcript_halts(config: Any, engine: Engine) -> Callable[[str], tuple[float, str] | None]:
    """A reader of a Claude Code session's terminal halt, from its transcript as its account's adapter reads it, else,
    for an account naming none, as this disk holds it. Raises `MultiplexerError` when that machine cannot be read."""
    transcripts = Path(config.board.get("transcripts", claude_sessions.DEFAULT_TRANSCRIPTS)).expanduser()
    reach = session_reopen.reaching_machine(config, engine)
    return claude_sessions.terminal_halt(partial(transcript_records.last_turn, transcripts, reach=reach))


def receiver_halts(config: Any, engine: Engine) -> Callable[[str], tuple[float, str] | None]:
    """`transcript_halts` for the receiver, which publishes a request's events whether or not a machine answers: a halt
    it cannot read is reported to the session intake stream, whose consumer reads it until it can."""
    halt = transcript_halts(config, engine)
    publisher = functools.cache(partial(session_intake.publisher, buckets.url(config)))  # opened at the first failure

    def of(session: str) -> tuple[float, str] | None:
        try:
            return halt(session)
        except (MultiplexerError, SQLAlchemyError) as error:  # the store names the session's account
            logger.warning("cannot tell whether session %s halted: %s", session, error)
        try:
            publisher()(session, session_intake.HALT_CHECK, datetime.now(UTC), False)
        except Unavailable:
            logger.warning("the halt of session %s is not read again", session, exc_info=True)
        return None

    return of


def halts(config: Any, engine: Engine) -> Callable[[str, str], float | None]:
    """When a harness's session halted for good, as `transcript_halts` reads it; None when its last turn is no such
    halt."""
    halt_of = transcript_halts(config, engine)

    def halted(harness: str, session: str) -> float | None:
        halt = halt_of(session) if harness == CLAUDE_CODE else None
        return halt and halt[0]

    return halted


def start(config: Any, log: EventLog, stop: StopEvent, ledger: Callable[[], SessionLedger]) -> None:
    """Run the consumer until `stop`. A Claude Code session whose turn ended in a terminal halt is ended with its settle,
    and what its exports opened in `ledger()` is closed. Raises `Unavailable` when the NATS server does not answer."""

    def bound(session: str) -> tuple[str, str | None]:
        with log.engine.connect() as db:
            for harness in config.session_harnesses():
                if task := session_tasks.bound(db, harness, session)[0]:
                    return harness, task
        return config.harness, None

    adapter = session_intake.SessionAdapter(
        log,
        bound,
        halts(config, log.engine),
        lambda harness, session: telemetry_log(ledger()).close(harness, session),
        partial(prompted.reported, buckets.state(config)),
    )
    url = buckets.url(config)
    consume(url, Intake(url), adapter, log.engine, dead_letters(url), Metrics(), stop)
