"""The Claude Code adapter: Claude Code's OpenTelemetry log export becomes events on the harness machine.

Point a session's log export at the receiver and every prompt, skill activation and reply
moves the session through the port's `events` map:

    CLAUDE_CODE_ENABLE_TELEMETRY=1 OTEL_LOGS_EXPORTER=otlp OTEL_EXPORTER_OTLP_PROTOCOL=http/json \\
    OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 OTEL_LOG_TOOL_DETAILS=1 \\
    OTEL_RESOURCE_ATTRIBUTES="vcs.ref.head.name=$(git branch --show-current)" claude

A launcher that appends `starpulse.session=<the id it gave the session>` to those attributes has each new session id of
that launch linked to the issued id's task.

A run that helps on a task without holding it, such as a scripted `claude -p`, names it with
`starpulse.spend_task=<task key>`: its spend counts on that task, in the phase the task is in at each request, and it is
never bound to it or listed under its holder, whatever `starpulse.session` it inherited.

    python -m starpulse.runtime.claude_code [--host ADDR] [--port 4318] [--config FILE]

With `--redactor MODULE:FUNCTION`, each shell command's text is also kept on its tool signal, passed through that
function with every heredoc body replaced by its length and SHA-256; without one only a hash of the command is kept.

What a session's events say about its own work is read against the `[analytics]` table of that config: a prompt's
opening labels it `human` or `injected` (the text is read once and never stored).

Events are appended to the event log in the database `--config` names (default `.starpulse/starpulse.toml` in the working
directory), the store `starpulse serve` reads.

The export marks no turn end, and a reply is exported as each text answer lands, mid-turn included,
so every reply stops the session until its next prompt or skill. A tool result moves nothing: a session at work
is read from its last OTel record (`event_log.sessions.activity`), never from its tool calls. An event is keyed by the task the board bound its
session to when it dispatched it (`event_log.sessions.tasks`), else by the session as a run: no branch or command text
names a task.

The adapter depends on nothing of a host project's: not its hooks, its `AGENTS.md` or its branch names.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from http.server import BaseHTTPRequestHandler
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.contracts.tasks.keys import native_keys
from starpulse.event_log.asks import usage_limits
from starpulse.event_log.log import events as machine_events
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.harness.adapters.inbound.otlp import (
    SETTLED,
    LogEvent,
)
from starpulse.harness.adapters.inbound.otlp import (
    routes as otlp_routes,
)
from starpulse.harness.model.claude import ClaudeHarness
from starpulse.harness.model.harness import HARNESS, ended_id

logger = logging.getLogger(__name__)

ACTOR = "claude-code"
CLAUDE = ClaudeHarness()
TASKS = native_keys("TASK")
_STARTED = "SESSION_STARTED"


@dataclass(frozen=True)
class ClaudeCodeAdapter:
    """Maps Claude Code's log events onto `MachineEvent` dicts, each under the task its session is bound to."""

    #: The task the board bound a session, launched under an issued id or none, to; None while it has bound it to none.
    task_of: Callable[[str, str], str | None] = lambda _session, _issued: None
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
        task = self.task_of(log.session, log.issued)
        event = name or CLAUDE.events[log.kind]
        return {
            "machine": HARNESS.name,
            "event": event,
            "task": task,
            "run": None if task else log.session,
            "actor": ACTOR,
            "time": self.clock() if log.time is None else log.time,
            **(
                {
                    "data": {
                        "session": log.session,
                        "background_tasks": list(log.background_tasks),
                        "blocked": log.blocked,
                    }
                }
                if name is None and log.kind == SETTLED
                # a start names its session: the task actor holds the task on it from its first prompt
                else {"data": {"session": log.session}}
                if event == _STARTED
                else {}
            ),
        }


def _moves(log: LogEvent) -> bool:
    return log.kind in CLAUDE.events


def routes(
    adapter: ClaudeCodeAdapter,
    publish: Callable[[dict], object],
    exports: Callable[[bytes], object] | None = None,
    limited: Callable[[dict[str, Any]], object] | None = None,
    turn_end: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[tuple[str, str], Callable[[BaseHTTPRequestHandler], tuple[int, str, bytes]]]:
    """The receiver's routes that publish each event an export maps to, hand `exports` each decoded export (the intake
    stream publishes it), hand `limited` each usage-limit report and answer each turn end with `turn_end`. Each session
    an export names with its issued id is looked up first, which links a new one."""

    def ingest(logs: list[LogEvent]) -> None:
        for event in adapter.events(logs):
            publish(event)

    return otlp_routes(ingest, exports, limited, turn_end, link_launch=adapter.task_of)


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


def limit_reporter(state: Bucket, engine: Engine) -> Callable[[dict[str, Any]], None]:
    """Keeps each usage-limit report of a session's `StopFailure` hook for the task actor, which alone decides whether
    the session moves to another account or waits, and holds the session's account full until the reset; a report naming
    no task, session or reset is dropped."""

    def report(payload: dict[str, Any]) -> None:
        task, session, until = (
            payload.get("task"),
            payload.get("session"),
            payload.get("until"),
        )
        if isinstance(task, str) and isinstance(session, str) and isinstance(until, int | float):
            try:  # the account first: the actor, woken by the report, starts on another
                if account := session_tasks.account_of(engine, CLAUDE_CODE, session):
                    usage_limits.hold(state, CLAUDE_CODE, account, float(until))
            except SQLAlchemyError:
                logger.warning("cannot read the account %s runs on", session, exc_info=True)
            usage_limits.report(state, task, session, float(until))

    return report


def _bound_task(
    log: EventLog,
    named: Callable[[str], str],
    session: str,
    issued: str = "",
    *,
    woken: Callable[[str], str | None] | None = None,
) -> str | None:
    """The task `session` is bound to, fail-open: a store that cannot be read names none, and the next event asks again.
    An unbound session is listed under `issued`, the id the board issued its launch; with none, as the board did not
    launch it, it binds, with the reason `woken` takes for that start, to the task it is `named` for."""
    # A holder stored before the board issued ids is a bridge URL, which no link names: it counts as no issued id.
    issued = "" if "://" in issued else issued
    try:
        with log.engine.connect() as db:
            if task := session_tasks.bound(db, CLAUDE_CODE, session)[0]:
                return task
            task = session_tasks.bound(db, CLAUDE_CODE, issued)[0] if issued else None
        if issued:
            if task:
                session_tasks.bind(log.engine, CLAUDE_CODE, session, task, under=issued)
            return task
        name = named(session)
        task = TASKS.canonical(name) if TASKS.matches(name) else None
        if task:
            reason = None if woken is None else woken(task)
            session_tasks.bind(log.engine, CLAUDE_CODE, session, task, reason=reason)
        return task
    except SQLAlchemyError:
        logger.warning("session map unreadable; event keyed by its session", exc_info=True)
        return None


def configured(
    config: Any,
    log: EventLog,
    exports: Callable[[bytes], object],
    end: Callable[[str], object],
    state: Bucket,
    turn_end: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    *,
    halted: Callable[[str], tuple[float, str] | None],
) -> dict[tuple[str, str], Callable[[BaseHTTPRequestHandler], tuple[int, str, bytes]]]:
    """The routes of the `claude_code` adapter `config` enables: each event appended to `log`, each decoded logs export
    handed to `exports`, usage-limit reports kept in `state`, and each session a terminal halt ended to `end`, which
    closes what its exports opened. `turn_end` answers each turn end. `halted` finds a session's terminal halt."""
    named = config.session_harnesses()[CLAUDE_CODE].named
    adapter = ClaudeCodeAdapter(
        partial(_bound_task, log, named, woken=partial(session_tasks.woken, state, within=config.session.attach_s)),
        halted=halted,
    )
    publish = publisher(log)

    def publish_event(event: dict) -> None:
        publish(event)
        if event["event"] == "SESSION_ENDED":
            end(event["session"])

    return routes(adapter, publish_event, exports, limit_reporter(state, log.engine), turn_end)
