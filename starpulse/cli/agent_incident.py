"""`board_incident`: ask the task actor to open a shared fault's incident, which files its owner task;
only the board-down type publishes straight to NATS."""

import argparse
import json
import re
import time
from collections.abc import Mapping
from typing import Any

from nats.errors import Error as NatsError

from starpulse.bridge.incident_publish import publish_incident
from starpulse.bridge.subjects import token
from starpulse.cli import agent_wire
from starpulse.cli.agent_subscribe import bridge
from starpulse.cli.agent_tasks import record_call, writer
from starpulse.contracts.adapters import MAX_CITES, REF_PATTERN
from starpulse.event_log.incident_requests import BOARD_DOWN
from starpulse.event_log.incident_scope import chosen


def _publish(port: int, board: str, subject: str, body: bytes) -> None:
    try:
        publish_incident(port, board, subject, body)
    except (NatsError, OSError, TimeoutError) as exc:
        raise agent_wire.CliError("unavailable", f"the NATS server did not take the incident: {exc}") from exc


def _request(args: argparse.Namespace, environ: Mapping[str, str], kind: str, key: str) -> None:
    base, path = agent_wire.server_url(args.server, environ), "/api/incidents"
    body = {
        "type": kind,
        "key": key,
        **({"owner": args.owner} if args.owner else {}),
        **({"kinds": args.kinds} if args.kinds else {}),
        **({"areas": args.areas} if args.areas else {}),
        **({"cites": args.cites} if args.cites else {}),
        **writer(args, environ),
    }
    status, reply = agent_wire.put(base, path, body | ({"failingPull": True} if args.failing_pull else {}))
    record_call(base, path, status, reply, ok=(202,), noun="task")


def open_incident(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """Ask the task actor to open `incident.<type>.<key>`: the actor files the incident's owner task, or joins the one it
    has, records the incident on it, parks the working tasks its scope covers on it (released when it is Done) and
    publishes it to NATS; the finder's own task is parked only by a `failing_pull` open when its own pull request fails.

    The scope is `--kinds` and `--areas`, else the type's `[bridge.incidents.<type>]` reach; one selecting nothing is
    refused before any request, so no owner is filed.

    With `--owner` that open task is the owner and none is filed. Only the board-down type (`starpulse`) publishes
    straight to NATS from here, so it works with the board down, and its body names no `task`. Its NATS server not
    answering fails the command only when the board did not answer either; with the request kept the answer says
    `published` false.
    """
    session = args.session or environ.get("STARPULSE_SESSION", "")
    if not session:
        raise agent_wire.CliError("usage", "no session; name one (`session`, `--session`) or set `STARPULSE_SESSION`")
    kind, key = token(args.type), token(args.key)
    if not (kind and key):
        raise agent_wire.CliError("refused", "an incident's type and key each need a letter, digit, `_` or `-`")
    cites = args.cites or []
    if len(cites) > MAX_CITES or not all(re.fullmatch(REF_PATTERN, ref) for ref in cites):
        raise agent_wire.CliError(
            "refused",
            f"`cites` takes at most {MAX_CITES} refs, such as `pipeline:woodpecker:<owner/repo>:<n>` or "
            "`test:pytest:<owner/repo>:<module path>`",
        )
    source = f"incident.{kind}.{key}"
    config = bridge(args)
    if chosen(args.kinds, args.areas, config.incidents.get(kind)) is None:
        raise agent_wire.CliError(
            "refused",
            f"incident {kind} selects no kind or area: name `kinds` or `areas`, or declare `[bridge.incidents.{kind}]`",
        )
    requested = False
    try:
        _request(args, environ, kind, key)
        requested = True
    except agent_wire.CliError as exc:
        if kind != BOARD_DOWN or exc.code != "unavailable":
            raise
    answer: dict[str, Any] = {"subject": source, "requested": requested}
    if kind != BOARD_DOWN:
        return answer | {"published": False}
    body = {"type": kind, "key": key, "finder": session, "task": None, "at": int(time.time())}
    if cites:
        body["cites"] = cites
    try:
        _publish(config.port, config.board, source, json.dumps(body).encode())
    except agent_wire.CliError:
        if not requested:
            raise
        return answer | {"published": False}
    return answer | {"published": True}
