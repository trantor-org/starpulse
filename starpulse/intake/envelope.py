"""The CloudEvents envelope every intake message wears: the full payload inside, nothing of it kept elsewhere."""

import base64
import json
from datetime import UTC, datetime
from typing import Any

from starpulse.intake.port import Delivery, Event

__all__ = ["decode", "encode"]

JSON_TYPE = "application/json"


def encode(adapter: str, delivery: Delivery, body: bytes, content_type: str | None) -> bytes:
    """The structured-mode CloudEvent of `body`: parsed under `data` when it is JSON, else base64 under `data_base64`."""
    event: dict[str, Any] = {
        "specversion": "1.0",
        "id": delivery.id,
        "source": f"/ingest/{adapter}",
        "type": delivery.type,
        "time": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    if delivery.subject:
        event["subject"] = delivery.subject
    try:
        event["data"] = json.loads(body)
        event["datacontenttype"] = JSON_TYPE
    except ValueError:
        event["data_base64"] = base64.b64encode(body).decode()
        event["datacontenttype"] = content_type or "application/octet-stream"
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
