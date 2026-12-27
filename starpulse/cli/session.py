"""`starpulse session report|collect|take`: what a session says of itself, the messages waiting for it and the task it
asks to hold, and `starpulse session-hook`, the hook StarPulse ships for Claude Code and Cursor.

    starpulse session report settled --session <id>
    starpulse session collect --session <id>
    starpulse session take <task>

`take` names the session by `--session`, else `$STARPULSE_SESSION`, else the variable the harness gives its own shell.

`session-hook` reads the hook's input on stdin. At a `Stop` it runs `session report`, `active` while a job the session
started still runs, else `settled`. Before a `board_take` tool call it writes the call's input back with the calling
`session` and `harness` in it, which a tool server is told by no harness. It leaves a session the board launched as it
is. Register both in Claude Code's settings:

    {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "starpulse session-hook", "timeout": 45}]}],
               "PreToolUse": [{"matcher": "mcp__starpulse__board_take",
                               "hooks": [{"type": "command", "command": "starpulse session-hook"}]}]}}

and in Cursor's `hooks.json`:

    {"version": 1, "hooks": {"preToolUse": [{"matcher": "MCP:board_take", "command": "starpulse session-hook"}]}}

The built-in starter puts `session-hook "<line>"` on a launch's own `SessionStart` hook: it posts the line to the
session's inbox and reports `opened`.

It always exits 0, as a hook that fails would hold the session's turn open, and names what it could not do on stderr.
"""

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from functools import partial
from typing import Any
from urllib.parse import quote

from starpulse.cli import agent_wire
lazy from starpulse.bridge.following import inbox
lazy from starpulse.cli import agent_cli
lazy from starpulse.cli.agent_tasks import record_call

#: A full StarPulse restart takes 16 to 20 s. With the last attempt's wait this stays inside the hook's 45 s.
_RESEND_FOR_S = 30.0
#: A starting or busy StarPulse queues the report and answers seconds later.
_ANSWER_WAIT_S = 8.0
#: A take is answered once the task actor has it, within its own 10 s.
_TAKE_WAIT_S = 15.0
#: The variable each harness gives its own shell with the session's id, and that harness's name.
_SHELL_SESSION = (("CLAUDE_CODE_SESSION_ID", "claude-code"), ("CURSOR_CONVERSATION_ID", "cursor"))
#: Each harness's event before a tool call, and the field of its input that names the session.
_BEFORE_TOOL = {"PreToolUse": ("session_id", "claude-code"), "preToolUse": ("conversation_id", "cursor")}


def _post(base: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return agent_wire.post(base, path, body, _ANSWER_WAIT_S)


def _call(
    args: argparse.Namespace,
    environ: Mapping[str, str],
    method: str,
    body: dict[str, Any],
    ok: int,
    send: Callable[[str, str, dict[str, Any]], tuple[int, dict[str, Any]]] = _post,
) -> Any:
    session = args.session or environ.get("STARPULSE_SESSION")
    if not session:
        raise agent_wire.CliError("usage", "name the session: --session or $STARPULSE_SESSION")
    base, path = agent_wire.server_url(args.server, environ), f"/api/v1/sessions/{quote(session, safe='')}:{method}"
    status, reply = send(base, path, body)
    if status != ok:
        record_call(base, path, status, reply, ok=())
    return reply


def report(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """Tell StarPulse what the session says of itself; one sent again with the same `--at` counts once."""
    body = {"event": args.event, **({"at": args.at} if args.at else {}), **({"blocked": True} if args.blocked else {})}
    _call(args, environ, "report", body, 202)
    return {"reported": args.event}


def collect(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """The messages waiting for the session, which StarPulse then holds as delivered."""
    return _call(args, environ, "collect", {}, 200, partial(agent_wire.send_keyed, send_once=_post))


def take(args: argparse.Namespace, environ: Mapping[str, str]) -> Any:
    """Ask StarPulse to hold `args.task` for this session, and return the session's row once it does."""
    named = {"session": args.session or environ.get("STARPULSE_SESSION", "")}
    if not named["session"]:
        found = ((environ[variable], harness) for variable, harness in _SHELL_SESSION if environ.get(variable))
        named["session"], named["harness"] = next(found, ("", ""))
    if not named["session"]:
        raise agent_wire.CliError("usage", "name the session: --session or $STARPULSE_SESSION")
    base = agent_wire.server_url(args.server, environ)
    path = f"/api/v1/tasks/{quote(args.task, safe='')}:take"
    status, reply = agent_wire.post(base, path, named, _TAKE_WAIT_S)
    if status != 200:
        record_call(base, path, status, reply, ok=())
    return reply


def _named_take(payload: Mapping[str, Any], environ: Mapping[str, str]) -> dict[str, Any] | None:
    """What the hook writes before a tool call: the take's input with the calling session in it, else nothing."""
    event = str(payload.get("hook_event_name"))
    field, harness = _BEFORE_TOOL[event]
    session, asked = payload.get(field), payload.get("tool_input")
    # the board's launch names its sessions to the tools itself, by the id it issued
    if not session or environ.get("STARPULSE_LAUNCH") or not isinstance(asked, dict):
        return None
    if not str(payload.get("tool_name")).endswith(("__board_take", ":board_take")):
        return None
    updated = {**asked, "session": session, "harness": harness}
    if event == "preToolUse":
        return {"permission": "allow", "updated_input": updated}  # Cursor's answer must name a permission
    return {"hookSpecificOutput": {"hookEventName": event, "updatedInput": updated}}


def hook(argv: Sequence[str], environ: Mapping[str, str] = os.environ) -> int:
    """Name the calling session on a take about to run. Else report what the hook's input names, again until StarPulse
    answers or `_RESEND_FOR_S` passed: a turn's end, or, for a session the built-in starter launched with its line as
    `argv`, that it opened, once handed that line."""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    if payload.get("hook_event_name") in _BEFORE_TOOL:
        if written := _named_take(payload, environ):
            print(json.dumps(written))
        return 0
    if not payload.get("session_id"):
        return 0
    session = str(payload["session_id"])
    match payload.get("hook_event_name"):
        case "Stop":
            jobs = payload.get("background_tasks") or ()
            running = any(isinstance(job, dict) and job.get("status") == "running" for job in jobs)
            event = "active" if running else "settled"
        case "SessionStart" if argv and payload.get("source") == "startup":
            event = "opened"
            if not inbox.post_own(environ, argv[0]):
                print(f"session {session} was not handed its line: {argv[0]}", file=sys.stderr)
                return 0
        case _:
            return 0
    at = datetime.now(UTC)
    say = ["session", "report", event, "--session", session, "--at", at.isoformat()]
    if payload.get("stop_hook_active") is True:
        say.append("--blocked")
    give_up = time.monotonic() + _RESEND_FOR_S
    while (answer := agent_cli.execute(say, environ))[0]:
        status, document = answer
        if status != 3 or time.monotonic() >= give_up:  # only an unavailable server may take it later
            lost = "open" if event == "opened" else "settle"
            print(f"session {session} at {at.timestamp()} {lost} lost: {document['error']}", file=sys.stderr)
            break
        # adr-exempt: retry
        time.sleep(1)
    return 0
