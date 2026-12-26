"""`starpulse session report|collect`: what a session says of itself and the messages waiting for it, and `starpulse
session-hook`, the turn-end hook StarPulse ships for Claude Code.

    starpulse session report settled --session <id>
    starpulse session collect --session <id>

`session-hook` is a `Stop` hook's command: it reads the hook's input on stdin and runs `session report`, `active` while a
job the session started still runs, else `settled`. Register it with a timeout of 45 seconds:

    {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "starpulse session-hook", "timeout": 45}]}]}}

It always exits 0, as a hook that fails would hold the session's turn open, and names a report it could not make on stderr.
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
lazy from starpulse.cli import agent_cli
lazy from starpulse.cli.agent_tasks import record_call

#: A full StarPulse restart takes 16 to 20 s. With the last attempt's wait this stays inside the hook's 45 s.
_RESEND_FOR_S = 30.0
#: A starting or busy StarPulse queues the report and answers seconds later.
_ANSWER_WAIT_S = 8.0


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
    _call(args, environ, "report", {"event": args.event, **({"at": args.at} if args.at else {})}, 202)
    return {"reported": args.event}


def collect(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """The messages waiting for the session, which StarPulse then holds as delivered."""
    return _call(args, environ, "collect", {}, 200, partial(agent_wire.send_keyed, send_once=_post))


def hook(argv: Sequence[str], environ: Mapping[str, str] = os.environ) -> int:
    """Report the turn end the hook's input names, again until StarPulse answers or `_RESEND_FOR_S` passed."""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    if not isinstance(payload, dict) or payload.get("hook_event_name") != "Stop" or not payload.get("session_id"):
        return 0
    jobs = payload.get("background_tasks") or ()
    event = "active" if any(isinstance(job, dict) and job.get("status") == "running" for job in jobs) else "settled"
    session, at = str(payload["session_id"]), datetime.now(UTC)
    say = ["session", "report", event, "--session", session, "--at", at.isoformat()]
    give_up = time.monotonic() + _RESEND_FOR_S
    while (answer := agent_cli.execute(say, environ))[0]:
        status, document = answer
        if status != 3 or time.monotonic() >= give_up:  # only an unavailable server may take it later
            print(f"session {session} at {at.timestamp()} settle lost: {document['error']}", file=sys.stderr)
            break
        # adr-exempt: retry
        time.sleep(1)
    return 0
