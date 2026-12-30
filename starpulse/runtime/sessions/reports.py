"""The consumer that puts each session's report in the event log (`intake.telemetry.session`), as the `contexts` worker runs it."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from starpulse.bridge.following.intake import Intake
from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import claude_sessions
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.harness.adapters.inbound.telemetry import telemetry_log
from starpulse.history.adapters.outbound.session_ledger import SessionLedger
from starpulse.intake.receiving.consume import dead_letters
from starpulse.intake.receiving.core import consume
from starpulse.intake.receiving.metrics import Metrics
from starpulse.intake.telemetry.session import SessionAdapter


def halts(config: Any) -> Callable[[str, str], float | None]:
    """When a harness's session halted for good, read from its transcript; None when its last turn is no such halt."""
    transcripts = Path(config.board.get("transcripts", claude_sessions.DEFAULT_TRANSCRIPTS)).expanduser()
    halt_of = claude_sessions.terminal_halt(lambda session: claude_sessions.last_turn(transcripts, session))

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

    adapter = SessionAdapter(
        log, bound, halts(config), lambda harness, session: telemetry_log(ledger()).close(harness, session)
    )
    url = f"nats://127.0.0.1:{config.bridge.port}"
    consume(url, Intake(url), adapter, log.engine, dead_letters(url), Metrics(), stop)
