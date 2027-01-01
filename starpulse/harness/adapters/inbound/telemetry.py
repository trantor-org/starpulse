"""The signals session and slice health fold, read from Claude Code's OTLP/HTTP log exports.

An export is `resourceLogs[].scopeLogs[].logRecords[]`, each record a bag of typed attributes. A record becomes one
`Signal`, keyed by Claude Code's `session.id` and ordered by its `event.timestamp`.

What a signal keeps is a count, a duration, a model or effort name, a tool, skill or decision name and the branch;
the tool output and account fields every such record also carries are never read; a prompt's text is read only
for its origin label and, when the instance configures a labeller, sent to it for its intent label, and never kept; a
reply's text is read only for whether its first sentence asks, and never kept; and
a shell tool's input is read only for the `git switch` or `git checkout` ref it names, which is kept as a `branch`
signal.

Records read: `user_prompt`, `api_request`, `tool_decision`, `tool_result`, `hook_execution_complete` (inside a turn), `skill_activated`, `assistant_response`, `compaction`.
"""

import hashlib
import importlib
import json
import logging
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any

from starpulse.contracts.sessions.signals import CLAUDE_CODE, Signal, main_thread_source
from starpulse.harness.adapters.inbound.otlp import (
    BRANCH,
    _attributes,
    _epoch,
    _records,
)
from starpulse.harness.model.activity import (
    SHELLS,
    activities,
    elide_heredocs,
    paths,
    run_names,
)
from starpulse.harness.model.analytics import Analytics
from starpulse.harness.model.intent_classification import intent_label

if TYPE_CHECKING:
    from starpulse.harness.model.claude_code_config import ClaudeCode
    from starpulse.history.ports.session_folds import SessionFolds
lazy from sqlalchemy.exc import SQLAlchemyError

lazy from starpulse.event_log.outbox.stream import Unavailable
lazy from starpulse.harness.adapters.outbound import step_seconds

__all__ = [
    "CLAUDE_CODE",
    "ExportedTelemetry",
    "Signal",
    "TelemetryLog",
    "exported_telemetry",
    "redactor",
    "signals",
    "telemetry_log",
]

log = logging.getLogger(__name__)


def _number(value: Any) -> int:
    try:
        return max(int(float(str(value))), 0)
    except ValueError, OverflowError:
        return 0


def _seconds(value: Any) -> float:
    return _number(value) / 1000


def _flag(value: Any) -> bool:
    return str(value).lower() == "true"


def _skill(attributes: dict[str, Any]) -> str:
    """The bare skill name: a plugin skill arrives as `plugin:skill`, and the analytics config keys on the bare one."""
    return str(attributes.get("skill.name") or "").rpartition(":")[2]


def _cost(value: Any) -> float | None:
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _input(attributes: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """A tool call's `tool_input` as the export gave it, parsed when it is a JSON object, and its raw text."""
    if (raw := attributes.get("tool_input")) is None:
        return {}, ""
    try:
        parsed = json.loads(str(raw))
    except ValueError:
        return {}, str(raw)
    if not isinstance(parsed, dict):
        return {}, str(raw)
    if full := _parameter(attributes, "full_command"):
        parsed = {**parsed, "command": full}
    return parsed, str(raw)


def _parameter(attributes: dict[str, Any], name: str) -> str:
    """One string of a Claude Code tool result's `tool_parameters`, empty when the export carries none: `full_command`
    is a shell command `tool_input` caps at 512 characters, `mcp_tool_name` the tool an `mcp_tool` call ran."""
    try:
        parameters = json.loads(str(attributes.get("tool_parameters")))
    except ValueError:
        return ""
    value = parameters.get(name) if isinstance(parameters, dict) else None
    return value if isinstance(value, str) else ""


def _command(tool_input: dict[str, Any]) -> str:
    """The shell command a tool call ran."""
    command = tool_input.get("command")
    return command if isinstance(command, str) else ""


def _call(attributes: dict[str, Any]) -> dict[str, Any]:
    """What a tool result's input says the call did: its activities and the paths it read and wrote."""
    tool = str(attributes.get("tool_name") or "")
    tool_input, raw = _input(attributes)
    reads, writes = paths(tool, tool_input, raw)
    # Claude Code reports a configured MCP server's tool as `mcp_tool`, with its own name in the parameters.
    ran = _parameter(attributes, "mcp_tool_name") or tool if tool == "mcp_tool" else tool
    return {"activities": tuple(activities(ran, tool_input)), "reads": tuple(reads), "writes": tuple(writes)}


def _ran(attributes: dict[str, Any], reading: Analytics) -> str:
    """What a tool call's seconds are labelled by: the first of the instance's `commands` it ran (a shell call's program
    or `command_runner` subcommand, or the name a `command_run` call gave), else its tool, an MCP tool by its server
    alone, so the labels stay few."""
    tool = str(attributes.get("tool_name") or "")
    tool_input = _input(attributes)[0]
    names: Iterable[Any] = ()
    # the export names a configured server's tool `mcp_tool`, and the tool and server only in its parameters
    server, _, name = tool.rpartition("__")
    called = _parameter(attributes, "mcp_tool_name") or (name if server else "")
    if tool in SHELLS:
        names = run_names(_command(tool_input), reading.command_runner)
    elif called == "command_run":
        names = (tool_input.get("name"),)
    if command := next((name for name in names if isinstance(name, str) and name in reading.commands), ""):
        return command
    if tool == "mcp_tool":
        return _parameter(attributes, "mcp_server_name") or tool
    return tool.split("__")[1] if tool.startswith("mcp__") else tool


def _label(text: Any, injected: tuple[str, ...]) -> str:
    """`injected` for a prompt whose opening is one of `injected`, `human` for any other, empty when the export
    carried no text (prompt logging off, or the exporter's `<REDACTED>`). Only the label leaves this function."""
    opening = str(text or "").lstrip()
    if not opening or opening == "<REDACTED>":
        return ""
    return "injected" if opening.startswith(injected) else "human"


def _named(text: Any, origins: tuple[tuple[str, tuple[str, ...]], ...]) -> str:
    opening = str(text or "").lstrip()
    return next((name for name, prefixes in origins if opening.startswith(prefixes)), "")


# A reply asks the operator when its first sentence ends in a question mark.
_OPENING_QUESTION = re.compile(r"(?:[^.!?\n]|[.!?](?!\s))*\?(?:\s|$)")


def _asks(text: Any) -> str:
    """`asks` for a reply whose first sentence ends in a question mark, empty for any other, or when the export
    carried no text (reply logging off, or the exporter's `<REDACTED>`). Only the mark leaves this function."""
    return "asks" if _OPENING_QUESTION.match(str(text or "").strip()) else ""


def _claude_origin(query_source: str) -> str:
    if query_source == "compact":
        return "auxiliary"
    return "main" if main_thread_source(query_source) in {"", "repl_main_thread", "sdk"} else "side"


def _claude(name: str, a: dict[str, Any]) -> Iterator[dict[str, Any]]:
    if name == "user_prompt":
        yield {"kind": "prompt", "name": str(a.get("command_name") or "")}
    elif name == "api_request":
        source = str(a.get("query_source") or "")
        origin = _claude_origin(source)
        yield {
            "kind": "request",
            "model": str(a.get("model") or ""),
            "effort": str(a.get("effort") or ""),
            "origin": origin,
            "agent": str(a.get("agent.name") or (source if origin == "side" else "")),
            "agent_id": str(a.get("agent_id") or ""),
            "detail": source,
            "seconds": _seconds(a.get("duration_ms")),
            "input": _number(a.get("input_tokens")),
            "output": _number(a.get("output_tokens")),
            "cache_read": _number(a.get("cache_read_tokens")),
            "cache_write": _number(a.get("cache_creation_tokens")),
            "cost": _cost(a.get("cost_usd")),
        }
    elif name == "tool_decision":
        yield {
            "kind": "decision",
            "name": str(a.get("tool_name") or ""),
            "ok": str(a.get("decision")) == "accept",
            "detail": str(a.get("source") or ""),
        }
    elif name == "tool_result":
        yield {
            "kind": "tool",
            "name": str(a.get("tool_name") or ""),
            "ok": _flag(a.get("success")),
            "seconds": _seconds(a.get("duration_ms")),
            **_call(a),
        }
    elif name == "hook_execution_complete" and a.get("prompt.id"):
        yield {"kind": "hook", "name": str(a.get("hook_name") or ""), "seconds": _seconds(a.get("total_duration_ms"))}
    elif name == "skill_activated":
        yield {"kind": "skill", "name": _skill(a)}
    elif name == "assistant_response":
        source = str(a.get("query_source") or "")
        yield {"kind": "reply", "origin": _claude_origin(source), "detail": _asks(a.get("response"))}
    elif name == "compaction":
        yield {"kind": "compaction", "name": str(a.get("trigger") or "")}


def redactor(setting: str) -> Callable[[str], str]:
    """The filter a `module:function` setting names, which a shell command passes through to be stored as text."""
    module, _, name = setting.partition(":")
    if not module or not name:
        raise ValueError(f"redactor {setting!r}: expected module:function")
    try:
        found = getattr(importlib.import_module(module), name, None)
    except ImportError as error:
        raise ValueError(f"redactor {setting!r}: {error}") from error
    if not callable(found):
        raise ValueError(f"redactor {setting!r} names no function (expected module:function)")
    return found


#: `git switch` or `git checkout`, its flags, then the ref it names (never a `--` pathspec).
_SWITCH = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?(?:switch|checkout)\s+((?:-(?!-\s)[\w-]+\s+)*)([^\s;&|<>-][^\s;&|<>]*)")


def _stored_command(attributes: dict[str, Any], redact: Callable[[str], str] | None) -> str:
    """A shell call's command as it may be kept: heredoc bodies as length and hash, the rest through `redact`, or
    without a redactor only the SHA-256 of the whole, which still tells a repeat.

    Empty for a tool that is not a shell, a call with no command, or when `redact` fails."""
    command = _command(_input(attributes)[0]) if str(attributes.get("tool_name")) in SHELLS else ""
    if not command:
        return ""
    try:
        kept = elide_heredocs(command)
        return redact(kept) if redact else f"sha256:{hashlib.sha256(kept.encode()).hexdigest()}"
    except Exception:
        log.exception("command redactor failed; the command is not stored")
        return ""


def signals(
    payload: Mapping[str, Any],
    redact: Callable[[str], str] | None = None,
    *,
    analytics: Analytics | None = None,
) -> list[Signal]:
    """The signals in an OTLP logs payload, in the order it carries them; records of events not read are skipped.

    A Claude Code shell result keeps its command passed through `redact`; with none, only the command's hash."""
    reading = analytics or Analytics()
    found: list[Signal] = []
    records = _records(payload, reading.eval_attribute)
    for resource_branch, resource_eval, entrypoint, _issued, spend_task, record in records:
        a = _attributes(record)
        session = str(a.get("session.id") or "")
        at = _epoch(a.get("event.timestamp"))
        if not session or at is None:
            continue
        name = str(a.get("event.name") or "").removeprefix("claude_code.")
        branch = resource_branch or (str(a.get(BRANCH)) if a.get(BRANCH) else None)
        record_eval = a.get(reading.eval_attribute) if reading.eval_attribute else None
        purpose = resource_eval or (str(record_eval) if record_eval else "")
        key = f"{CLAUDE_CODE}:{session}:{name}:{a.get('event.sequence')}:{a.get('event.timestamp')}"
        turn = str(a.get("prompt.id") or "")
        for parts in _claude(name, a):
            if parts["kind"] == "tool":
                parts = {**parts, "command": _stored_command(a, redact), "ran": _ran(a, reading)}
            elif parts["kind"] == "prompt":
                origin = _label(a.get("prompt"), reading.injected_openings)
                intent = (
                    intent_label(reading.labeller, str(a["prompt"])) if reading.labeller and origin == "human" else ""
                )
                parts = {
                    **parts,
                    "detail": origin
                    if origin == "injected"
                    else _named(a.get("prompt"), reading.session_origins) or origin,
                    "label": intent,
                }
            found.append(
                Signal(
                    CLAUDE_CODE,
                    session,
                    time=at,
                    key=key,
                    branch=branch,
                    turn=turn,
                    eval=purpose,
                    entrypoint=entrypoint,
                    spend_task=spend_task,
                    **parts,
                )
            )
        if str(a.get("tool_name")) in SHELLS and (switch := _SWITCH.search(_command(_input(a)[0]))):
            found.append(
                Signal(
                    CLAUDE_CODE,
                    session,
                    "branch",
                    at,
                    f"{key}:branch",
                    branch,
                    name=switch[2],
                    turn=turn,
                    eval=purpose,
                    entrypoint=entrypoint,
                    spend_task=spend_task,
                )
            )
        if (
            reading.completion_call
            and name == "tool_result"
            and str(a.get("tool_name")) in SHELLS
            and reading.completion_call.search(_command(_input(a)[0]))
        ):
            found.append(
                Signal(
                    CLAUDE_CODE,
                    session,
                    "deliver",
                    at,
                    f"{key}:deliver",
                    branch,
                    turn=turn,
                    eval=purpose,
                    entrypoint=entrypoint,
                    spend_task=spend_task,
                )
            )
    return found


class TelemetryLog:
    """Where the adapters put the signals an export gave: each export advances its sessions' ledgers (`SessionLedger`),
    and no signal is kept past it.

    `publish` raises the store's error, so the intake consumer delivers the export again. A replayed export changes no
    ledger.
    """

    def __init__(self, ledger: SessionFolds) -> None:
        self._ledger = ledger

    def publish(self, found: Iterable[Signal]) -> None:
        step_seconds.unassigned(self._ledger.apply(list(found)))

    def close(self, harness: str, session: str) -> None:
        """Count the case `session` left open as unfinished; fails open like `publish`."""
        try:
            self._ledger.close(harness, session)
        except SQLAlchemyError, Unavailable:
            step_seconds.dropped(harness)
            log.warning("session ledger unwritable; its open case is not stored", exc_info=True)


class ExportedTelemetry(TelemetryLog):
    """The `Telemetry` port: an export read with the instance's redactor and analytics, its seconds counted as it is
    published."""

    def __init__(
        self, ledger: SessionFolds, redact: Callable[[str], str] | None = None, analytics: Analytics | None = None
    ) -> None:
        super().__init__(ledger)
        self._redact, self._analytics = redact, analytics

    def read(self, export: Mapping[str, Any]) -> list[Signal]:
        return signals(export, self._redact, analytics=self._analytics)

    def publish(self, found: Iterable[Signal]) -> None:
        found = list(found)
        super().publish(found)
        step_seconds.observe(found)


def telemetry_log(ledger: SessionFolds) -> TelemetryLog:
    """The `TelemetryLog` that advances `ledger`."""
    return TelemetryLog(ledger)


def exported_telemetry(settings: ClaudeCode, analytics: Analytics | None, ledger: SessionFolds) -> ExportedTelemetry:
    """The telemetry of an instance with `settings` and `analytics`, folding into `ledger`. Raises `ValueError` for a
    redactor that cannot be loaded."""
    return ExportedTelemetry(ledger, redactor(settings.redactor) if settings.redactor else None, analytics)
