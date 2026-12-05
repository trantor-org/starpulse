"""Encoding of the API's bodies: each one validated through its model before it is sent."""

from collections import Counter
from typing import Any

from pydantic import BaseModel, TypeAdapter

from starpulse.board.model.feed.shared import LIVE_WINDOW_S
from starpulse.contracts.api.declared import BODIES
from starpulse.machine_engine.model.board_lanes import done_lanes

_ADAPTERS: dict[int, TypeAdapter[Any]] = {}


def encode(kind: str, data: Any) -> bytes:
    """The JSON bytes of `data` as the route `kind` may send it, raising `ValidationError` for a body no model of
    `BODIES[kind]` accepts; the page reads only fields a model names."""
    adapter = _adapter(BODIES[kind])  # built once: building one costs more than a small body
    body = adapter.validate_python(data)
    # a model dumps through its own serializer: the union's tries each member in turn, 4x slower on a 200 KB body
    if isinstance(body, BaseModel):
        return body.__pydantic_serializer__.to_json(body, by_alias=True, exclude_unset=True)
    return adapter.dump_json(body, by_alias=True, exclude_unset=True)


def _adapter(annotation: Any) -> TypeAdapter[Any]:
    if (adapter := _ADAPTERS.get(id(annotation))) is None:
        adapter = _ADAPTERS[id(annotation)] = TypeAdapter(annotation)
    return adapter


def recent_settled(data: dict[str, Any]) -> dict[str, Any]:
    """The tasks created or settled in the 24 hours before the snapshot, the window the writer holds: the page draws
    the day's arrivals from them, and a page's local midnight is never further back."""
    since = data["now"] - LIVE_WINDOW_S
    return {
        task_id: entry
        for task_id, entry in data["settled"].items()
        if (entry["created"] or 0) >= since or (entry["at"] or 0) >= since
    }


def settled_counts(data: dict[str, Any]) -> Counter:
    """How many of the settled tasks each milestone has completed."""
    done = done_lanes(data["roles"]["done"])
    return Counter(e["milestone"] for e in data["settled"].values() if e["milestone"] and e["state"] in done)


def milestone_done(data: dict[str, Any], counted: Counter | None = None) -> dict[str, int]:
    """Each milestone's completed count: its settled Tasks (`counted`, when the caller holds them) plus the Done ones a
    read-model feed counted off the board."""
    return dict((settled_counts(data) if counted is None else counted) + Counter(data.get("milestone_done", {})))
