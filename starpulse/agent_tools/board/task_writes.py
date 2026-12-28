"""What a board write shares across the MCP tools: who writes, the start criteria `until` names, and a route's answer as a result or error."""

import argparse
import contextlib
from collections.abc import Mapping, Sequence
from typing import Any

from starpulse.agent_tools.client import api_client
from starpulse.board.model.view import AGENT
from starpulse.contracts.values.task_values import CriteriaKind


def writer(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, str]:
    """Who a task write names as its writer: the agent, with the session and harness `--session` and `--harness` give,
    else `STARPULSE_SESSION` and `STARPULSE_HARNESS`; one neither gives is left out, and the server records it anonymous."""
    named = {
        "session": args.session or environ.get("STARPULSE_SESSION", ""),
        "harness": args.harness or environ.get("STARPULSE_HARNESS", ""),
    }
    return {"actor": AGENT, **{key: value for key, value in named.items() if value}}


_CRITERION_KEYS = {"query": "subject", "accept_met": "acceptMet", "expect_by": "expectBy"}


def start_criteria(items: Sequence[str]) -> list[dict[str, Any]]:
    """The Start Criteria `--until` names: each item an event subject, or an event criterion object or a list of them
    written as YAML or JSON. An item that reads as neither goes as a subject, which the board refuses."""
    return list({entry["id"]: entry for item in items for entry in _criteria(item)}.values())


def _criteria(item: str) -> list[dict[str, Any]]:
    parsed = None
    if item.lstrip()[:1] in "{[" or "\n" in item.strip() or ": " in item:
        import yaml  # deferred: a read verb loads this module

        from starpulse.yaml_load import load_yaml

        with contextlib.suppress(yaml.YAMLError):
            parsed = load_yaml(item)
    found: list[Any] = parsed if isinstance(parsed, list) else [parsed]
    if not (
        found
        and all(
            isinstance(each, dict) and isinstance(each.get("id"), str) and each.get("kind") == CriteriaKind.EVENT
            for each in found
        )
    ):
        return [{"id": item, "kind": CriteriaKind.EVENT, "subject": item}]
    return [
        {
            _CRITERION_KEYS.get(key, key): str(value) if key in ("commit", "expect_by", "expectBy") else value
            for key, value in each.items()
        }
        for each in found
    ]


#: The causes of a 404 that names a record the board does not hold (open or at all).
_ABSENT = frozenset({"not_a_record", "not_open", "not_on_board", "no_record"})


def record_call(
    base: str,
    path: str,
    status: int,
    reply: Any,
    *,
    ok: tuple[int, ...] = (200,),
) -> dict[str, Any]:
    """The JSON object a milestone, doc or task route answered with, or the `api_client.CliError` its status maps to."""
    document = reply if isinstance(reply, dict) else {}
    if status in ok and document:
        return document
    refusal = api_client.refusal_of(document)
    message = api_client.said(document) or f"{base} answered {status} for {path}: is it a StarPulse server?"
    if status == 404 and "error" in document:
        # A 404 whose cause names a missing record is not found; any other is a board that keeps no such records.
        raise api_client.CliError("not_found" if refusal.cause.lower() in _ABSENT else "unavailable", message)
    if status in (400, 403, 409, 422):
        # A 400 or 422 names the request model and the schema of the field it refused, so the caller sees a valid value.
        fields = {key: refusal.fields[key] for key in ("model", "schema", "duplicateSearch") if key in refusal.fields}
        raise api_client.CliError("refused", message, **fields)
    raise api_client.CliError("unavailable", f"{base}: {message}")
