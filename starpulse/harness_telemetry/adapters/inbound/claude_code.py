"""The Claude Code adapter: Claude Code's OpenTelemetry log export becomes events on the harness machine.

Point a session's log export at the receiver and every prompt, skill activation, tool result and reply
moves the session through the port's `events` map:

    CLAUDE_CODE_ENABLE_TELEMETRY=1 OTEL_LOGS_EXPORTER=otlp OTEL_EXPORTER_OTLP_PROTOCOL=http/json \\
    OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 OTEL_LOG_TOOL_DETAILS=1 \\
    OTEL_RESOURCE_ATTRIBUTES="vcs.ref.head.name=$(git branch --show-current)" claude

    python -m starpulse.runtime.claude_code [--host ADDR] [--port 4318] [--config FILE]

With `--redactor MODULE:FUNCTION`, each shell command's text is also kept on its tool signal, passed through that
function with every heredoc body replaced by its length and SHA-256; without one only a hash of the command is kept.

What a session's events say about its own work is read against the `[analytics]` table of that config: a prompt's
opening labels it `human` or `injected` (the text is read once and never stored).

Events are appended to the event log in the database `--config` names (default `starpulse.toml` in the working
directory), the store `starpulse serve` reads.

The export marks no turn end, and a reply is exported as each text answer lands, mid-turn included,
so every reply stops the session and its next tool call starts it again. A `Skill` tool result moves
nothing: the `skill_activated` record for the same call already did. An event is keyed by the task the board bound its
session to when it dispatched it (`event_log.session_tasks`), else by the session as a run: no branch or command text
names a task.

The adapter depends on nothing of a host project's: not its hooks, its `AGENTS.md` or its branch names.
"""

import argparse
import logging
import os
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from starpulse.contracts.signals import CLAUDE_CODE
from starpulse.contracts.task_keys import native_keys
from starpulse.event_log import claude_sessions, session_tasks, usage_limits
from starpulse.event_log import events as machine_events
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.opening import open_event_log
from starpulse.event_log.stream import Unavailable
from starpulse.event_log.wake import StopEvent
from starpulse.flow_metrics.adapters.outbound.session_ledger import SessionLedger
from starpulse.harness_telemetry.adapters.inbound.otlp import (
    SETTLED,
    TOOL_RESULT,
    LogEvent,
    receiver,
)
from starpulse.harness_telemetry.adapters.inbound.telemetry import (
    telemetry_log,
)
from starpulse.harness_telemetry.adapters.outbound import step_seconds
from starpulse.harness_telemetry.adapters.outbound.claude import ClaudeHarness
from starpulse.harness_telemetry.model.claude_code_config import ClaudeCode
from starpulse.harness_telemetry.model.harness import HARNESS, ended_id

logger = logging.getLogger(__name__)

#: Builds the publisher of a decoded logs export for `settings` and `config`, whose consumer runs until the event is set;
#: the runtime supplies it, since the intake stream is a tier above this package.
Exports = Callable[[ClaudeCode, Any, EventLog, StopEvent, SessionLedger], Callable[[bytes], None]]
#: The session ledger of a config and its event log, which the runtime builds over the ledgers bucket it owns.
LedgerOf = Callable[[Any, EventLog], SessionLedger]
ACTOR = "claude-code"
CLAUDE = ClaudeHarness()
DEFAULT_PORT = 4318
TASKS = native_keys("TASK")


@dataclass(frozen=True)
class ClaudeCodeAdapter:
    """Maps Claude Code's log events onto `MachineEvent` dicts, each under the task its session is bound to."""

    #: The task the board bound a session to, or None while it has bound it to none.
    task_of: Callable[[str], str | None] = lambda _session: None
    clock: Callable[[], float] = lambda: datetime.now().timestamp()
    #: The turn each session last settled on: every `Stop` hook of one settle completes, and only the first counts.
    #: Any other event of the session that moves the harness clears it, so a turn a blocking `Stop` hook resumed settles again on its next stop.
    settled: dict[str, str] = field(default_factory=dict, compare=False)
    #: A session's terminal halt, its time and text, when its last turn is one: a settle that follows it ends the session.
    halted: Callable[[str], tuple[float, str] | None] = lambda _session: None

    def events(self, logs: list[LogEvent]) -> list[dict]:
        """The events `logs` move the harness machine by, in order."""
        found = []
        for log in logs:
            if _moves(log) and self._first(log):
                found.append(self._event(log))
                halt = self.halted(log.session) if log.kind == SETTLED else None
                if halt and (log.time is None or halt[0] <= log.time):  # a settle older than the halt is another turn's
                    found.append(self._ended(log, halt[0]))
        return found

    def _first(self, log: LogEvent) -> bool:
        if log.kind != SETTLED or not log.prompt:
            self.settled.pop(log.session, None)
            return True
        first = self.settled.get(log.session) != log.prompt
        self.settled[log.session] = log.prompt
        if not first:
            logger.info(
                "settle of session %s dropped: prompt %s already settled",
                log.session,
                log.prompt,
            )
        return first

    def _ended(self, log: LogEvent, at: float) -> dict:
        return {
            **self._event(log, "SESSION_ENDED"),
            "event_id": ended_id(log.session, f"halt-{at}"),
            "session": log.session,
        }

    def _event(self, log: LogEvent, name: str | None = None) -> dict:
        task = self.task_of(log.session)
        return {
            "machine": HARNESS.name,
            "event": name or CLAUDE.events[log.kind],
            "task": task,
            "run": None if task else log.session,
            "actor": ACTOR,
            "time": self.clock() if log.time is None else log.time,
            **(
                {"data": {"background_tasks": list(log.background_tasks)}}
                if name is None and log.kind == SETTLED
                else {}
            ),
        }


def _moves(log: LogEvent) -> bool:
    return log.kind in CLAUDE.events and not (log.kind == TOOL_RESULT and log.tool_name == "Skill")


def handler(
    adapter: ClaudeCodeAdapter,
    publish: Callable[[dict], object],
    exports: Callable[[bytes], object] | None = None,
    metrics: tuple[str, Callable[[], bytes]] | None = None,
    limited: Callable[[dict[str, Any]], object] | None = None,
) -> type[BaseHTTPRequestHandler]:
    """An OTLP/HTTP logs handler that publishes each event an export maps to, hands `exports` each decoded export (the
    intake stream publishes it), hands `limited` each usage-limit report and serves `metrics` (a content type and a
    renderer) at `GET /metrics`."""

    def ingest(logs: list[LogEvent]) -> None:
        for event in adapter.events(logs):
            publish(event)

    return receiver(ingest, exports, metrics, limited)


def publisher(log: EventLog) -> Callable[[dict], int | None]:
    """Appends each event the adapter maps to `log`, fail-open."""

    def publish(event: dict) -> int | None:
        return machine_events.publish(
            event["machine"],
            event["event"],
            actor=event["actor"],
            task=event["task"],
            run=event["run"],
            now=event["time"],
            event_id=event.get("event_id"),
            data=event.get("data"),
            log=log,
        )

    return publish


def limit_reporter(state: Bucket) -> Callable[[dict[str, Any]], None]:
    """Keeps each usage-limit report of a session's `StopFailure` hook for the task actor, which alone decides whether
    the session moves to another account or waits; a report naming no task, session or reset is dropped."""

    def report(payload: dict[str, Any]) -> None:
        task, session, until = (
            payload.get("task"),
            payload.get("session"),
            payload.get("until"),
        )
        if isinstance(task, str) and isinstance(session, str) and isinstance(until, int | float):
            usage_limits.report(state, task, session, float(until))

    return report


def _bound_task(log: EventLog, sessions: Path, session: str) -> str | None:
    """The task `session` is bound to, fail-open: a store that cannot be read names none, and the next event asks again.
    A session the board never dispatched, as one the task actor resumed on a parked task, binds to the task its running
    record is named for."""
    try:
        with log.engine.connect() as db:
            task = session_tasks.bound(db, CLAUDE_CODE, session)[0]
        record = claude_sessions.record_of(sessions, session) if task is None else None
        if record and TASKS.matches(name := str(record.get("name", ""))):
            task = TASKS.canonical(name)
            session_tasks.bind(log.engine, CLAUDE_CODE, session, task)
        return task
    except SQLAlchemyError:
        logger.warning("session map unreadable; event keyed by its session", exc_info=True)
        return None


def bind(
    settings: ClaudeCode,
    config: Any,
    log: EventLog,
    exports: Callable[[bytes], object],
    ledger: SessionLedger,
    listening: socket.socket | None = None,
    *,
    state: Bucket,
) -> ThreadingHTTPServer:
    """The receiver listening on `listening`, the socket `serve` keeps open across a worker replacement, else on
    `settings`' address, appending to `log`, closing sessions through `ledger`, keeping usage-limit reports in `state`
    and handing `exports` each decoded logs export. Raises `OSError` for an address that cannot be bound."""
    telemetry = telemetry_log(ledger)

    transcripts = Path(config.board.get("transcripts", claude_sessions.DEFAULT_TRANSCRIPTS)).expanduser()
    sessions = claude_sessions.sessions_dir(os.environ)
    adapter = ClaudeCodeAdapter(
        partial(_bound_task, log, sessions),
        halted=claude_sessions.terminal_halt(partial(claude_sessions.last_turn, transcripts)),
    )

    publish = publisher(log)

    def publish_event(event: dict) -> None:
        publish(event)
        if event["event"] == "SESSION_ENDED":
            telemetry.close(CLAUDE_CODE, event["session"])

    receiver = handler(
        adapter,
        publish_event,
        exports,
        (step_seconds.CONTENT_TYPE, step_seconds.exposition),
        limit_reporter(state),
    )
    if listening is None:
        return ThreadingHTTPServer((settings.host, settings.port), receiver)
    server = ThreadingHTTPServer(listening.getsockname()[:2], receiver, bind_and_activate=False)
    server.socket.close()  # closing the held socket ends this process's copy; a delivery before the next accept queues
    server.socket = listening
    return server


def start(
    config: Any,
    log: EventLog,
    stop: StopEvent,
    exports: Exports,
    ledger: SessionLedger,
    listening: socket.socket | None = None,
    *,
    state: Bucket,
) -> Callable[[], None]:
    """The `claude-code` context: serve the `claude_code` adapter on threads, on `listening` when `serve` holds the socket, until
    `stop` is set, which closes the listener.

    Raises `ValueError` without the adapter enabled or with a redactor that cannot be loaded, and `OSError` when the address is
    taken, which the `contexts` process retries with a backoff. Returns the context's reload, which has nothing to
    re-read: enabling the adapter is a restart block."""
    if config.claude_code is None:
        raise ValueError("the claude-code context needs the claude_code adapter enabled")
    consuming = StopEvent()  # ends the otel consumer with the listener, or at once when the listener cannot start
    try:
        server = bind(
            config.claude_code,
            config,
            log,
            exports(config.claude_code, config, log, consuming, ledger),
            ledger,
            listening,
            state=state,
        )
    except Exception:
        consuming.set()
        raise

    def close() -> None:
        stop.wait()
        consuming.set()
        server.shutdown()
        server.server_close()

    threading.Thread(target=server.serve_forever, name="claude-code-receiver", daemon=True).start()
    threading.Thread(target=close, name="claude-code-close", daemon=True).start()
    return lambda: None


def main(
    argv: list[str] | None = None,
    *,
    discover: Callable[[Path | None], Path | None],
    load: Callable[[Path | None], Any],
    exports: Exports,
    ledger_of: LedgerOf,
    state_of: Callable[[Any], Bucket],
) -> None:
    """Serve the receiver; `discover` and `load` read the root config and `exports` publishes to the intake stream and `ledger_of` builds the session ledger, which the runtime owns and passes in, as `state_of` opens the `state` bucket."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--config", type=Path, help="the TOML config whose database holds the event log")
    parser.add_argument(
        "--redactor",
        metavar="MODULE:FUNCTION",
        help="the filter a shell command's text passes through before it is stored; without one only its hash is stored",
    )
    args = parser.parse_args(argv)
    settings = ClaudeCode(args.host, args.port, redactor=args.redactor)

    try:
        path = discover(args.config)
        config = load(path)
        log = open_event_log(config.database_url, path)
    except (OSError, ValueError) as exc:
        parser.error(f"{args.config or 'starpulse.toml'}: {exc}")

    try:
        ledger = ledger_of(config, log)
        server = bind(
            settings, config, log, exports(settings, config, log, StopEvent(), ledger), ledger, state=state_of(config)
        )
    except (ValueError, Unavailable) as exc:
        parser.error(str(exc))

    print(f"claude code adapter on {args.host}:{args.port}", flush=True)
    server.serve_forever()
