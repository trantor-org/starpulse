"""`starpulse session report|collect|take`: what a session says of itself, the messages waiting for it and the task it
asks to hold.

    starpulse session report settled --session <id>
    starpulse session collect --session <id>
    starpulse session take <task>

`take` names the session by `--session`, else `$STARPULSE_SESSION`, else the variable the harness gives its own shell.
"""

import argparse
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote

from starpulse.agent_tools.client import api_client
lazy from starpulse.agent_tools.board.task_writes import record_call
lazy from starpulse.sessions import hook_rules

#: A starting or busy StarPulse queues the report and answers seconds later.
_ANSWER_WAIT_S = 8.0
#: A take is answered once the task actor has it, within its own 10 s.
_TAKE_WAIT_S = 15.0
_CLAUDE_CODE_HOOK = "/api/v1/sessions:hook?harness=claude-code"
#: The variable each harness gives its own shell with the session's id, and that harness's name.
_SHELL_SESSION = (("CLAUDE_CODE_SESSION_ID", "claude-code"), ("CURSOR_CONVERSATION_ID", "cursor"))


def _post(base: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return api_client.post(base, path, body, _ANSWER_WAIT_S)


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
        raise api_client.CliError("usage", "name the session: --session or $STARPULSE_SESSION")
    base, path = api_client.server_url(args.server, environ), f"/api/v1/sessions/{quote(session, safe='')}:{method}"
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
    return _call(args, environ, "collect", {}, 200, partial(api_client.send_keyed, send_once=_post))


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
