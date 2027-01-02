"""Claude Code's OTLP/HTTP JSON log events, read into the ones a machine moves on.

The export is `resourceLogs[].scopeLogs[].logRecords[]`, each record a bag of
typed attributes (`stringValue`, `intValue` as a string, `boolValue`). Only
`user_prompt`, `tool_result`, `skill_activated` and `assistant_response` (bare or
`claude_code.`-prefixed) are kept, and of each only what an adapter keys on: the
account fields, prompt and reply text every such record also carries are never
read into a `LogEvent`. The branch is the resource's `vcs.ref.head.name` and the entrypoint its
`claude_code.entrypoint` (`cli`, `sdk-cli`), which a launch sets through `OTEL_RESOURCE_ATTRIBUTES`; the export names
neither itself. A board launch also sets `starpulse.session`, the id the board issued it, which outlives a change of
the harness's own `session.id`.

`routes` serves the export and the hooks over OTLP/HTTP:

POST /v1/logs   an OTLP/HTTP logs export as JSON (`http/json`), plain or gzipped. Answers 200 `{}` once the
                intake stream acked it (`otel.py`), 503 while it cannot so the exporter retries, and 413 for an
                export the stream will never take. A fault of the machine-event consumer is logged and still
                answered 200. A body that is not JSON is 400, a protobuf body 415, a body over 8 MiB 413.
POST /v1/hooks/stop
                a Claude Code `Stop` hook's input as JSON, a settle: the session, the turn (`prompt_id`) and the
                background tasks it still runs. An HTTP hook posts to `/api/v1/sessions:hook` instead; a session
                whose hooks predate it still posts here, and only one of the two may be registered.
                Answers 200 `{}` like a logs export; a body that is not a JSON object is 400.
POST /v1/hooks/limit
                a Claude Code `StopFailure` hook's report that a session stopped on its account's usage limit, as JSON:
                the `task`, `session` and the epoch `until` the account is full to. Answers 200 `{}`; a body that is
                not a JSON object is 400.
POST /v1/hooks/turn-end
                a `Stop` hook's input as JSON, asked before the turn ends. Answers 200 with the task actor's
                `{"declared": true}`, or `{"declared": false, "missing": <text>}` for a stop to refuse; declared when no
                actor runs or it fails.
GET  /healthz   200 `ok`
"""

import gzip
import json
import logging
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from typing import Any

from starpulse.event_log.outbox.stream import Rejected, Unavailable

__all__ = [
    "ASSISTANT_RESPONSE",
    "BRANCH",
    "ENTRYPOINT",
    "SETTLED",
    "SKILL_ACTIVATED",
    "TOOL_RESULT",
    "USER_PROMPT",
    "LogEvent",
    "parse",
    "parse_stop",
    "receiver",
    "routes",
]

log = logging.getLogger(__name__)

USER_PROMPT = "user_prompt"
TOOL_RESULT = "tool_result"
SKILL_ACTIVATED = "skill_activated"
ASSISTANT_RESPONSE = "assistant_response"
#: The session settled: its `Stop` hook sent its input to `/v1/hooks/stop` (`/api/v1/sessions:hook` takes it now).
SETTLED = "settled"
LOGS = "/v1/logs"
STOP = "/v1/hooks/stop"
LIMIT = "/v1/hooks/limit"
TURN_END = "/v1/hooks/turn-end"
#: The fields of a background task the settle keeps.
BACKGROUND_FIELDS = ("id", "type", "status", "command")
#: The slash commands whose `user_prompt` ends the session rather than starting a turn, so it reads as a reply: no later
#: record ends that turn, and a settle would count as the holder going idle again.
EXIT_COMMANDS = frozenset({"exit", "quit"})
#: The built-in slash commands, aliases as typed, Claude Code runs with no model turn: their `user_prompt` is dropped,
#: since no record ends a turn it would start, and a reply would stop a turn already running. A command not listed here
#: or in `BARE_LOCAL_COMMANDS` starts one.
LOCAL_COMMANDS = frozenset(
    [
        "access",
        "add-dir",
        "advisor",
        "agents",
        "allowed-tools",
        "android",
        "app",
        "artifacts",
        "autocompact",
        "bashes",
        "branch",
        "btw",
        "buddy",
        "bug",
        "cd",
        "changelog",
        "checkpoint",
        "chrome",
        "clear",
        "color",
        "compact",
        "config",
        "context",
        "continue",
        "copy",
        "cost",
        "desktop",
        "diff",
        "effort",
        "export",
        "extra-usage",
        "fast",
        "feedback",
        "focus",
        "fork",
        "heapdump",
        "help",
        "hooks",
        "ide",
        "import",
        "install-github-app",
        "install-slack-app",
        "ios",
        "keybindings",
        "list-agents",
        "login",
        "logout",
        "marketplace",
        "mcp",
        "memory",
        "mobile",
        "model",
        "new",
        "output-style",
        "passes",
        "peers",
        "permissions",
        "plugin",
        "plugins",
        "powerup",
        "privacy-settings",
        "radio",
        "rate-limit-options",
        "rc",
        "recap",
        "release-notes",
        "reload-plugins",
        "reload-skills",
        "remote-control",
        "remote-env",
        "rename",
        "reset",
        "restart",
        "resume",
        "rewind",
        "sandbox",
        "scroll-speed",
        "settings",
        "setup-bedrock",
        "setup-vertex",
        "share",
        "skill-doctor",
        "skills",
        "stats",
        "status",
        "stickers",
        "stop",
        "tasks",
        "teleport",
        "terminal-setup",
        "theme",
        "tp",
        "tui",
        "undo",
        "update",
        "upgrade",
        "usage",
        "usage-credits",
        "vim",
        "voice",
        "web-setup",
        "workflows",
    ]
)
#: The built-ins that run with no model turn only when typed alone: an argument can start one. The record redacts the
#: prompt, so its `prompt_length`, the slash and the name, tells the two apart.
BARE_LOCAL_COMMANDS = frozenset({"background", "bg", "goal", "plan"})
_KINDS = {
    spelling: kind
    for kind in (USER_PROMPT, TOOL_RESULT, SKILL_ACTIVATED, ASSISTANT_RESPONSE)
    for spelling in (kind, f"claude_code.{kind}")
}
BRANCH = "vcs.ref.head.name"
ENTRYPOINT = "claude_code.entrypoint"
ISSUED = "starpulse.session"
#: The task a run's spend counts on, which takes and joins nothing; a run that names one links no issued id.
SPEND_TASK = "starpulse.spend_task"
MAX_BODY = 8 * 1024 * 1024


@dataclass(frozen=True)
class LogEvent:
    """One kept log record. `skill` is set for a skill activation; the tool fields for a tool result; `prompt` and
    `background_tasks` (each task's id, type, status and command) for a settle, the turn it ended and what runs on.

    `time` is the record's `event.timestamp` in epoch seconds, None when absent.
    """

    session: str
    sequence: int
    kind: str
    tool_name: str = ""
    tool_use_id: str = ""
    success: bool = False
    tool_input: dict[str, Any] = field(default_factory=dict)
    skill: str = ""
    prompt: str = ""
    time: float | None = None
    background_tasks: tuple[dict[str, str], ...] = ()
    #: A settle of a turn a `Stop` hook kept going.
    blocked: bool = False
    #: The id the board issued the session's launch, empty for one the board did not launch.
    issued: str = ""


def _value(wrapped: Any) -> Any:
    if not isinstance(wrapped, dict):
        return None
    for key in ("stringValue", "intValue", "boolValue", "doubleValue"):
        if key in wrapped:
            return wrapped[key]
    return None


def _attributes(record: dict[str, Any]) -> dict[str, Any]:
    attributes = record.get("attributes")
    if not isinstance(attributes, list):
        return {}
    return {a["key"]: _value(a.get("value")) for a in attributes if isinstance(a, dict) and "key" in a}


def _records(
    payload: Mapping[str, Any], eval_attribute: str = ""
) -> Iterator[tuple[str | None, str | None, str, str, str, dict[str, Any]]]:
    """Each log record with the branch, eval purpose, entrypoint, issued id and spend task its resource names."""
    resources = payload.get("resourceLogs")
    for resource in resources if isinstance(resources, list) else ():
        scopes = resource.get("scopeLogs") if isinstance(resource, dict) else None
        described = resource.get("resource") if isinstance(resource, dict) else None
        attributes = _attributes(described) if isinstance(described, dict) else {}
        branch = attributes.get(BRANCH)
        purpose = attributes.get(eval_attribute) if eval_attribute else None
        entrypoint = str(attributes.get(ENTRYPOINT) or "")
        spend_task = str(attributes.get(SPEND_TASK) or "")
        # such a run inherits the id of the session that started it, and listing it there would hand it that session
        issued = "" if spend_task else str(attributes.get(ISSUED) or "")
        for scope in scopes if isinstance(scopes, list) else ():
            records = scope.get("logRecords") if isinstance(scope, dict) else None
            for record in records if isinstance(records, list) else ():
                if isinstance(record, dict):
                    named = (str(branch) if branch else None), (str(purpose) if purpose else None)
                    yield *named, entrypoint, issued, spend_task, record


def _epoch(timestamp: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(timestamp)).timestamp()
    except ValueError:
        return None


def _tool_input(raw: Any) -> dict[str, Any]:
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _kind(record: dict[str, Any], attributes: dict[str, Any]) -> str | None:
    name = str(attributes.get("event.name") or _value(record.get("body")))
    kind, command = _KINDS.get(name), attributes.get("command_name")
    if kind != USER_PROMPT:
        return kind
    if command in EXIT_COMMANDS:
        return ASSISTANT_RESPONSE
    # a skill or command of the user's own may share a built-in's name
    if attributes.get("command_source") != "builtin":
        return kind
    bare = command in BARE_LOCAL_COMMANDS and str(attributes.get("prompt_length")) == str(len(f"/{command}"))
    return None if bare or command in LOCAL_COMMANDS else kind


def parse(payload: dict[str, Any]) -> list[LogEvent]:
    """The prompts, tool results, skill activations and replies in an OTLP logs payload, in the order it carries them."""
    events = []
    for _branch, _purpose, _entrypoint, issued, _spend_task, record in _records(payload):
        attributes = _attributes(record)
        kind = _kind(record, attributes)
        session = attributes.get("session.id")
        sequence = attributes.get("event.sequence")
        if kind is None or not session or not str(sequence).isdigit():
            continue
        events.append(
            LogEvent(
                session=str(session),
                sequence=int(str(sequence)),
                kind=kind,
                tool_name=str(attributes.get("tool_name") or ""),
                tool_use_id=str(attributes.get("tool_use_id") or ""),
                success=str(attributes.get("success")).lower() == "true",
                tool_input=_tool_input(attributes.get("tool_input")),
                skill=str(attributes.get("skill.name") or ""),
                prompt=str(attributes.get("prompt.id") or ""),
                time=_epoch(attributes.get("event.timestamp")),
                issued=issued,
            )
        )
    return events


def _issued_sessions(payload: dict[str, Any]) -> set[tuple[str, str]]:
    """Each `(session, issued id)` an export names, over every record: one of a kind `parse` drops names them too."""
    return {
        (str(session), issued)
        for *_, issued, _spend_task, record in _records(payload)
        if issued and (session := _attributes(record).get("session.id"))
    }


def parse_stop(payload: dict[str, Any]) -> list[LogEvent]:
    """The settle a `Stop` hook's input is: none without a session id, else one with the turn and the tasks it lists."""
    session, tasks = payload.get("session_id"), payload.get("background_tasks")
    if not (isinstance(session, str) and session):
        return []
    kept = tuple(
        {key: str(task.get(key) or "") for key in BACKGROUND_FIELDS}
        for task in (tasks if isinstance(tasks, list) else ())
        if isinstance(task, dict)
    )
    log.info("stop hook settle: session=%s prompt=%s background_tasks=%d", session, payload.get("prompt_id"), len(kept))
    return [
        LogEvent(
            session=session,
            sequence=0,
            kind=SETTLED,
            prompt=str(payload.get("prompt_id") or ""),
            background_tasks=kept,
            blocked=payload.get("stop_hook_active") is True,
        )
    ]


def routes(
    ingest: Callable[[list[LogEvent]], None],
    on_export: Callable[[bytes], object] | None = None,
    limited: Callable[[dict[str, Any]], object] | None = None,
    turn_end: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    link_launch: Callable[[str, str], object] | None = None,
) -> dict[tuple[str, str], Callable[[BaseHTTPRequestHandler], tuple[int, str, bytes]]]:
    """The routes of the module docstring by method and path, each reading its request and returning the status, content
    type and body to reply with: they parse each logs export and hand its events to `ingest`, one call per POST, each
    usage-limit report to `limited` and each turn end to `turn_end`, whose answer is the reply.

    `link_launch`, when given, is called with each `(session, issued id)` a logs export names, before `on_export`, whose
    reader of the export so finds what it linked.

    `on_export`, when given, is called with each logs export's decoded body before `ingest`, and publishes it to the
    intake stream: `Unavailable` answers 503 and `Rejected` 413, and nothing is ingested, so the exporter's retry
    replays the whole export."""

    def answered(status: int, body: bytes = b"{}") -> tuple[int, str, bytes]:
        return status, "application/json", body

    def post(request: BaseHTTPRequestHandler) -> tuple[int, str, bytes]:
        if "json" not in request.headers.get("Content-Type", ""):
            return answered(415, b'{"error": "send OTLP as json: set encoding = \\"json\\" on the exporter"}')
        try:
            length = int(request.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            return answered(400)
        if length > MAX_BODY:
            return answered(413)
        raw = request.rfile.read(length)
        try:
            if request.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            payload: Any = json.loads(raw)
        except OSError, EOFError, zlib.error, ValueError:
            return answered(400)
        if not isinstance(payload, dict):
            return answered(400)
        if request.path == LIMIT:
            try:
                if limited is not None:
                    limited(payload)
            except Exception:
                log.exception("consumer failed on a usage-limit report")
            return answered(200)
        if request.path == TURN_END:
            answer: dict[str, Any] = {"declared": True}
            try:
                if turn_end is not None:
                    answer = turn_end(payload)
            except Exception:
                log.exception("consumer failed on a turn end")
            return answered(200, json.dumps(answer).encode())
        logs = request.path == LOGS
        events = (parse if logs else parse_stop)(payload)
        if link_launch is not None and logs:
            try:
                for session, issued in _issued_sessions(payload):
                    link_launch(session, issued)
            except Exception:
                log.exception("consumer failed on the launches of %d events", len(events))
        if on_export is not None and logs:
            try:
                on_export(raw)
            except Unavailable:
                log.exception("export of %d events was not published", len(events))
                return answered(503)
            except Rejected:
                log.exception("export of %d events was refused by the stream", len(events))
                return answered(413)
        try:
            ingest(events)
        except Exception:
            log.exception("consumer failed on a batch of %d events", len(events))
        return answered(200)

    return {
        **{("POST", path): post for path in (LOGS, STOP, LIMIT, TURN_END)},
        ("GET", "/healthz"): lambda _request: (200, "text/plain", b"ok"),
    }


def receiver(
    ingest: Callable[[list[LogEvent]], None],
    on_export: Callable[[bytes], object] | None = None,
    metrics: tuple[str, Callable[[], bytes]] | None = None,
    limited: Callable[[dict[str, Any]], object] | None = None,
) -> type[BaseHTTPRequestHandler]:
    """A request handler serving `routes` for a server of the caller's own. `metrics`, when given, is the content type and
    renderer of the exposition `GET /metrics` answers."""
    served = routes(ingest, on_export, limited)
    if metrics:
        served[("GET", "/metrics")] = lambda _request: (200, metrics[0], metrics[1]())

    class Handler(BaseHTTPRequestHandler):
        def _serve(self) -> None:
            route = served.get((self.command, self.path))
            status, content_type, body = route(self) if route else (404, "application/json", b"{}")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _serve

        def log_message(self, format: str, *args: Any) -> None:
            log.debug(format, *args)

    return Handler
