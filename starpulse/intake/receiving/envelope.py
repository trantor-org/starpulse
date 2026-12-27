"""The CloudEvents envelope every intake message wears: the payload's declared fields inside, nothing else of it kept."""

import base64
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from starpulse.history.adapters.outbound import sieve
from starpulse.intake.declaration import project
from starpulse.intake.receiving.port import Delivery, Event

__all__ = ["decode", "encode"]

JSON_TYPE = "application/json"


def encode(adapter: str, delivery: Delivery, body: bytes, kept: Iterable[str]) -> bytes:
    """The structured-mode CloudEvent of `body`, its JSON object cut to the `kept` paths under `data`. Raises `ValueError`
    for a body that is no JSON object: a raw body is never kept."""
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("the body is no JSON object")
    event: dict[str, Any] = {
        "specversion": "1.0",
        "id": delivery.id,
        "source": f"/ingest/{adapter}",
        "type": delivery.type,
        "time": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    if delivery.subject:
        event["subject"] = delivery.subject
    event["data"] = kept_data = project(data, kept)
    sieve.count(adapter, delivery.type, sieve.KEPT if kept_data == data else sieve.PROJECTED)
    event["datacontenttype"] = JSON_TYPE
    return json.dumps(event).encode()


def decode(raw: bytes) -> Event:
    """The `Event` in a CloudEvent `encode` made; raises `ValueError` for anything else."""
    event = json.loads(raw)
    if not isinstance(event, dict) or event.get("specversion") != "1.0":
        raise ValueError("not a CloudEvent")
    if "data_base64" in event:
        if not isinstance(event["data_base64"], str):
            raise ValueError("data_base64 is not a string")
        data = base64.b64decode(event["data_base64"])
    else:
        data = event["data"]
    return Event(event["id"], event["type"], event.get("subject", ""), data)
