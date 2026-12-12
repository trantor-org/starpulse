"""When the MCP tool set the service serves last changed: a session's process started before it never re-lists its tools."""

import hashlib
import json
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol

STATE = "mcp.served_tools"


class Kept(Protocol):
    """The part of the event log a worker keeps its state in."""

    def state(self, name: str) -> tuple[int, Any | None]: ...

    def put_state(self, name: str, state: Any) -> None: ...


def fingerprint(tools: Iterable[tuple[str, str, Mapping[str, Any]]]) -> str:
    """A digest of each tool's name, description and input schema, in the order given."""
    return hashlib.sha256(json.dumps(list(tools), sort_keys=True).encode()).hexdigest()


def noted(log: Kept, now: Callable[[], float] = time.time) -> Callable[[str], None]:
    """What records each fingerprint the service serves: the time moves only when the fingerprint differs from the kept one."""
    known: list[str | None] = [None]

    def note(current: str) -> None:
        if known[0] == current:
            return
        kept = log.state(STATE)[1] or {}
        if kept.get("fingerprint") != current:
            log.put_state(STATE, {"fingerprint": current, "since": now()})
        known[0] = current

    return note


def since(log: Kept) -> float | None:
    """When the tool set last changed, None before any was recorded."""
    kept = log.state(STATE)[1]
    return float(kept["since"]) if kept else None
