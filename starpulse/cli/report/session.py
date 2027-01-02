"""`starpulse session report|collect|take`: what a session says of itself, the messages waiting for it and the task it
asks to hold.

    starpulse session report settled --session <id>
    starpulse session collect --session <id>
    starpulse session take <task>

`take` names the session by `--session`, else `$STARPULSE_SESSION`, else the variable the harness gives its own shell.
"""

import argparse
import json
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from starpulse.agent_tools.client import api_client
lazy from starpulse.agent_tools.board.task_writes import record_call
lazy from starpulse.sessions import hook_rules

#: A starting or busy StarPulse queues the report and answers seconds later.
_ANSWER_WAIT_S = 8.0
#: A take is answered once the task actor has it, within its own 10 s.
_TAKE_WAIT_S = 15.0
_CLAUDE_CODE_HOOK = "/api/v1/sessions:hook?harness=claude-code"
#: The variable each harness gives its own shell with the session's id, and that harness's name; Grok's shell sets
#: Cursor's variable too, so Grok's is read first.
_SHELL_SESSION = (
    ("CLAUDE_CODE_SESSION_ID", "claude-code"),
    ("GROK_SESSION_ID", "grok"),
    ("CURSOR_CONVERSATION_ID", "cursor"),
)


def _post(base: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return api_client.post(base, path, body, _ANSWER_WAIT_S)


def _path(base: str, session: str, method: str) -> str:
    # `:method` of the session its harness calls `session`, addressed by the UUID StarPulse lists it under
    query = urlencode({"filter": f"session = {json.dumps(session, ensure_ascii=False)}"})
    if not (listed := api_client.read_json(base, f"/api/v1/sessions?{query}")["sessions"]):
        raise api_client.CliError("not_found", f"StarPulse holds no session {session}: take a task with it first")
    return f"/api/v1/sessions/{listed[0]['id']}:{method}"


def _answered(base: str, path: str, sent: tuple[int, dict[str, Any]], ok: int) -> dict[str, Any]:
    status, reply = sent
    if status != ok:
        record_call(base, path, status, reply, ok=())
    return reply


def _named_session(args: argparse.Namespace, environ: Mapping[str, str]) -> tuple[str, str]:
    # the session the verb names and the server it is sent to
    if not (session := args.session or environ.get("STARPULSE_SESSION")):
        raise api_client.CliError("usage", "name the session: --session or $STARPULSE_SESSION")
    return session, api_client.server_url(args.server, environ)


def report(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """Tell StarPulse what the session says of itself; one sent again with the same `--at` counts once."""
    body = {"event": args.event, **({"at": args.at} if args.at else {}), **({"blocked": True} if args.blocked else {})}
    session, base = _named_session(args, environ)
    path = _path(base, session, "report")
    _answered(base, path, _post(base, path, body), 202)
    return {"reported": args.event}


def collect(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """The messages waiting for the session, which StarPulse then holds as delivered."""
    session, base = _named_session(args, environ)
    # looked up apart from the send: a lookup that failed posted nothing, so it leaves no outcome unknown
    path = api_client.retried(partial(_path, base, session, "collect"))
    return _answered(base, path, api_client.send_keyed(base, path, {}, send_once=_post), 200)


def take(args: argparse.Namespace, environ: Mapping[str, str]) -> Any:
    """Ask StarPulse to hold `args.task` for this session, and return the session's row once it does. A session its
    harness gave an inbox posts it first, as its hooks do: how it was opened decides whether it may take one."""
    named = {"session": args.session or environ.get("STARPULSE_SESSION", "")}
    if not named["session"]:
        found = ((environ[variable], harness) for variable, harness in _SHELL_SESSION if environ.get(variable))
        named["session"], named["harness"] = next(found, ("", ""))
    if not named["session"]:
        raise api_client.CliError("usage", "name the session: --session or $STARPULSE_SESSION")
    base = api_client.server_url(args.server, environ)
    if named.get("harness") == "claude-code" and (headers := hook_rules.inbox_headers(environ)):
        posted = {"hook_event_name": "PreToolUse", "session_id": named["session"], "cwd": str(Path.cwd())}
        status, reply = api_client.post(base, _CLAUDE_CODE_HOOK, posted, _ANSWER_WAIT_S, headers=headers)
        if status != 200:
            record_call(base, _CLAUDE_CODE_HOOK, status, reply, ok=())
    path = f"/api/v1/tasks/{quote(args.task, safe='')}:take"
    status, reply = api_client.post(base, path, named, _TAKE_WAIT_S)
    if status != 200:
        record_call(base, path, status, reply, ok=())
    return reply
