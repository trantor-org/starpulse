"""The token and run-event helpers every push route shares."""

import hmac
import math
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any, get_args

from pydantic import ValidationError

from starpulse.contracts.events.adapter_records import Rerun, RunStatus
from starpulse.contracts.values.spelling import spelled
from starpulse.runs.model import run_events
from starpulse.runs.model.config import Producer

#: The largest event body accepted: a run event is a few hundred bytes, so this only stops a sender filling memory.
MAX_BODY = 64 * 1024
#: The largest CloudEvents batch accepted: `MAX_BATCH` events of a few hundred bytes each, with room for long keys.
MAX_BATCH_BODY = 1024 * 1024


def tokens(instances: Iterable[Producer], environ: Mapping[str, str]) -> dict[str, str]:
    """Each instance's ingest token, by instance name, from the variable its `token_env` names.

    Raises `ValueError` for a named variable that is unset or empty, and for two instances holding one token, since a
    token must say which instance it speaks for."""
    found: dict[str, str] = {}
    for instance in instances:
        if not instance.token_env:
            continue
        if not (token := environ.get(instance.token_env)):
            raise ValueError(f"runs instance {instance.name}: {instance.token_env} is not set")
        if twin := next((name for name, other in found.items() if hmac.compare_digest(other, token)), None):
            raise ValueError(f"runs instances {twin} and {instance.name} hold the same token; each needs its own")
        found[instance.name] = token
    return found


def token_owner(tokens: Mapping[str, str], authorization: str | None) -> str | None:
    """The instance the bearer token belongs to; every token is compared, so the time taken names none of them."""
    scheme, _, presented = (authorization or "").partition(" ")
    owner = None
    for name, token in tokens.items():
        if hmac.compare_digest(token.encode(), presented.encode()) and scheme.lower() == "bearer" and presented:
            owner = name
    return owner


def run_event(event: object) -> dict[str, Any] | str:
    """`event` when it is a run event the contract allows, else the reason it is refused."""
    if not isinstance(event, dict):
        return "the body must be a JSON object"
    for key in ("workflow", "run_id"):
        if not (isinstance(event.get(key), str) and event[key]):
            return f"{key} must be non-empty text"
    if event.get("event") not in run_events.EVENTS:
        return f"event must be one of {', '.join(run_events.EVENTS)}"
    status = event.get("status")
    if isinstance(status, str):
        event = event | {"status": spelled(status, get_args(RunStatus))}
    if event.get("status") not in get_args(RunStatus):
        return f"status must be one of {', '.join(get_args(RunStatus))}"
    if "time" in event and not _epoch(event["time"]):
        return "time must be epoch seconds"
    step, depends = event.get("step"), event.get("depends")
    if step is not None and not (isinstance(step, str) and step):
        return "step must be non-empty text"
    if depends is not None and not (
        step is not None and isinstance(depends, list) and all(isinstance(name, str) for name in depends)
    ):
        return "depends must be a list of step names and needs step"
    return event


_TEXT_FACTS = ("task", "commit", "failure", "url", "raw")
#: The largest whole number a Jobs row's SQLite integer column holds.
_INT_MAX = 2**63 - 1


def run_facts(data: Mapping[str, Any]) -> dict[str, Any] | str:
    """The facts of a Jobs row that run event `data` carries as the entry names them, or the reason `data` is refused:
    `task`, `commit`, `failure`, `url` and `raw` are text, `params` an object of text values, `pr` and `attempt` whole numbers from 1 to 2**63 - 1, and `startedAt` (a step's
    start) an RFC 3339 time with an offset, which becomes `started`, epoch seconds."""
    facts: dict[str, Any] = {}
    for key in _TEXT_FACTS:
        if key in data:
            if not (isinstance(data[key], str) and data[key]):
                return f"{key} must be non-empty text"
            facts[key] = data[key]
    for key in ("pr", "attempt"):
        if key in data:
            if not (isinstance(data[key], int) and not isinstance(data[key], bool) and 1 <= data[key] <= _INT_MAX):
                return f"{key} must be a whole number from 1 to {_INT_MAX}"
            facts[key] = data[key]
    if "params" in data:
        if not (isinstance(data["params"], dict) and all(isinstance(v, str) for v in data["params"].values())):
            return "params must be an object of text values"
        facts["params"] = data["params"]
    if "startedAt" in data:
        try:
            started = datetime.fromisoformat(data["startedAt"])
        except TypeError, ValueError:
            started = None
        if started is None or started.tzinfo is None:
            return "startedAt must be an RFC 3339 time with an offset"
        facts["started"] = started.timestamp()
    return facts


def workflow_facts(data: Mapping[str, Any]) -> dict[str, Any] | str:
    """The facts of a workflow event's `data` as the entry names them, or the reason `data` is refused: `schedule` is a
    list of cron texts, `pool` and `startUrl` text, and `rerun` an object with `key`, `repeats` and `step`, each text or
    null (`repeats` is needed for a `step`)."""
    facts: dict[str, Any] = {}
    if "schedule" in data:
        if not (isinstance(data["schedule"], list) and all(isinstance(cron, str) for cron in data["schedule"])):
            return "schedule must be a list of cron expressions"
        facts["schedule"] = data["schedule"]
    for key, column in (("pool", "pool"), ("startUrl", "start_url")):
        if key in data:
            if not isinstance(data[key], str):
                return f"{key} must be text"
            facts[column] = data[key]
    if "rerun" in data:
        try:
            facts["rerun"] = None if data["rerun"] is None else Rerun.model_validate(data["rerun"]).model_dump()
        except ValidationError:
            return "rerun must name its key, repeats and step, each text or null, and a step needs repeats"
    return facts


def _epoch(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value) and value >= 0
