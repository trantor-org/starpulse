"""When the MCP tool set the service serves last changed: a session's process started before it never re-lists its tools."""

import hashlib
import http.client
import json
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol
from urllib.parse import quote, urlencode

logger = logging.getLogger(__name__)

STATE = "mcp.served_tools"
_CHILD_TIMEOUT_S = 5.0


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


def current(log: Kept) -> str:
    """The fingerprint recorded last, empty before any was."""
    return (log.state(STATE)[1] or {}).get("fingerprint", "")


def _asked(port: int, method: str, path: str, body: dict[str, str] | None = None) -> bool:
    """Whether the `mcp-listen` child on loopback `port` answered 204; False too when none runs, which holds no stream."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=_CHILD_TIMEOUT_S)
    try:
        sent = None if body is None else json.dumps(body)
        connection.request(method, path, sent, {"content-type": "application/json"} if sent else {})
        return connection.getresponse().status == 204
    except OSError, http.client.HTTPException:
        return False
    finally:
        connection.close()


def tell(port: int, current: str) -> None:
    """Tell the `mcp-listen` child on `port` the fingerprint of the tools now served, which it notifies its streams of."""
    if not _asked(port, "POST", "/tools", {"fingerprint": current}):
        logger.warning("mcp-listen on port %d was not told of the served tools", port)


def listening(port: int, session: str, current: str) -> bool:
    """Whether `session` holds an open listen stream on the `mcp-listen` child that was told of the `current` tool set."""
    return _asked(port, "GET", f"/listening/{quote(session, safe='')}?{urlencode({'tools': current})}")


def heard(port: int | None, log: Kept) -> Callable[[str], bool]:
    """Whether a session holds a listen stream told of the tools recorded now; never, where `port` names no child."""
    return lambda session: port is not None and listening(port, session, current(log))


def since(log: Kept) -> float | None:
    """When the tool set last changed, None before any was recorded."""
    kept = log.state(STATE)[1]
    return float(kept["since"]) if kept else None
