"""`board_incident`: ask the task actor to post a shared fault's incident to its topic, which files its owner task;
only the board-down topic (`global`) publishes straight to NATS."""

import argparse
import json
import re
import time
from collections.abc import Mapping
from typing import Any

from nats.errors import Error as NatsError

from starpulse.agent_tools.board.subscribe_tools import bridge
from starpulse.agent_tools.board.task_writes import record_call, writer
from starpulse.agent_tools.client import api_client
from starpulse.bridge.publishing.incident_publish import publish_incident
from starpulse.bridge.subjects.naming import token
from starpulse.contracts.events.adapter_records import MAX_CITES, REF_PATTERN
from starpulse.event_log.tasks.incident_scope import GLOBAL


def _publish(port: int, board: str, subject: str, body: bytes) -> None:
    try:
        publish_incident(port, board, subject, body)
    except (NatsError, OSError, TimeoutError) as exc:
        raise api_client.CliError("unavailable", f"the NATS server did not take the incident: {exc}") from exc


def _request(args: argparse.Namespace, environ: Mapping[str, str], kind: str, key: str, failure: str) -> None:
    base, path = api_client.server_url(args.server, environ), "/api/v1/incidents"
    body = {
        "type": kind,
        "key": key,
        **({"owner": args.owner} if args.owner else {}),
        "failure": failure,
        **({"cites": args.cites} if args.cites else {}),
        **writer(args, environ),
    }
    status, reply = api_client.post(base, path, body | ({"failingPull": True} if args.failing_pull else {}))
    record_call(base, path, status, reply, ok=(202,))


def open_incident(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """Ask the task actor to open `incident.<type>.<key>`, `type` its topic: the actor files the incident's owner task, or
    joins the one it has, records the incident on it, parks the finder's own task on it (released when it is Done; with
    `failing_pull` only while its own pull request fails) and publishes it to NATS, where each session subscribed to the
    topic judges whether it touches its own work. A topic with no `[bridge.topics.<topic>]` table is refused before any
    request, so no owner is filed.

    `failure` names what failed, the operation and its error line: the owner task states it, and an open naming none is
    refused before any request.

    With `--owner` that open task is the owner and none is filed. Only the board-down topic (`global`) publishes
    straight to NATS from here, so it works with the board down, and its body names no `task`. Its NATS server not
    answering fails the command only when the board did not answer either; with the request kept the answer says
    `published` false.
    """
    session = args.session or environ.get("STARPULSE_SESSION", "")
    if not session:
        raise api_client.CliError("usage", "no session; name one (`session`, `--session`) or set `STARPULSE_SESSION`")
    failure = (args.failure or "").strip()
    if not failure:
        raise api_client.CliError(
            "refused", "an incident needs its `failure`: the operation that failed and its error line"
        )
    kind, key = token(args.type), token(args.key)
    if not (kind and key):
        raise api_client.CliError("refused", "an incident's topic and key each need a letter, digit, `_` or `-`")
    cites = args.cites or []
    if len(cites) > MAX_CITES or not all(re.fullmatch(REF_PATTERN, ref) for ref in cites):
        raise api_client.CliError(
            "refused",
            f"`cites` takes at most {MAX_CITES} refs, such as `pipeline:woodpecker:<owner/repo>:<n>` or "
            "`test:pytest:<owner/repo>:<module path>`",
        )
    source = f"incident.{kind}.{key}"
    config = bridge(args)
    if kind not in config.incident_requires:
        raise api_client.CliError(
            "refused",
            f"incident topic {kind} is not declared: post to one of {sorted(config.incident_requires)}, or declare "
            f"`[bridge.topics.{kind}]`",
        )
    requested = False
    try:
        _request(args, environ, kind, key, failure)
        requested = True
    except api_client.CliError as exc:
        if kind != GLOBAL or exc.code != "unavailable":
            raise
    answer: dict[str, Any] = {"subject": source, "requested": requested}
    if kind != GLOBAL:
        return answer | {"published": False}
    body = {"type": kind, "key": key, "finder": session, "task": None, "failure": failure, "at": int(time.time())}
    if cites:
        body["cites"] = cites
    try:
        _publish(config.port, config.board, source, json.dumps(body).encode())
    except api_client.CliError:
        if not requested:
            raise
        return answer | {"published": False}
    return answer | {"published": True}
