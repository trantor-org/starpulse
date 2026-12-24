"""When the MCP tool set the service serves last changed: a session's process started before it never re-lists its tools."""

import hashlib
import http.client
import json
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib.parse import quote, urlencode

from starpulse.event_log import kept
from starpulse.event_log.bucket import Bucket

logger = logging.getLogger(__name__)

STATE = "mcp.served_tools"
_CHILD_TIMEOUT_S = 5.0


def fingerprint(tools: Iterable[tuple[str, str, Mapping[str, Any]]]) -> str:
    """A digest of each tool's name, description and input schema, in the order given."""
    return hashlib.sha256(json.dumps(list(tools), sort_keys=True).encode()).hexdigest()


def noted(state: Bucket, now: Callable[[], float] = time.time) -> Callable[[str], None]:
    """What records each fingerprint the service serves: the time moves only when the fingerprint differs from the kept one."""
    known: list[str | None] = [None]

    def note(current: str) -> None:
        if known[0] == current:
            return
        if (kept.load(state, STATE) or {}).get("fingerprint") != current:
            kept.keep(state, STATE, {"fingerprint": current, "since": now()})
        known[0] = current

    return note


def current(state: Bucket) -> str:
    """The fingerprint recorded last, empty before any was."""
    return (kept.load(state, STATE) or {}).get("fingerprint", "")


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


def tell(port: int, current: str, session: str = "") -> None:
    """Tell the `mcp-listen` child on `port` the fingerprint of the tools now served, which it notifies its streams of; a
    `session` has it notify that session's streams alone, whatever the fingerprint."""
    body = {"fingerprint": current} | ({"session": session} if session else {})
    if not _asked(port, "POST", "/tools", body):
        logger.warning("mcp-listen on port %d was not told of the served tools", port)


def retell(port: int, current: str, session: str = "") -> None:
    """Tell the child the `current` tools again, though they did not change: a session that listed the tools while the
    board could not be read, or before its task moved to another lane, holds a list the unchanged fingerprint never
    replaces. A moved task is its `session`'s alone, as every stream told lists the tools again. With none, every stream
    is told: the child tells only a change, so it is told one and then `current`, and ends told of `current`."""
    if session:
        tell(port, current, session)
        return
    tell(port, "")
    tell(port, current)


def listening(port: int, session: str, current: str) -> bool:
    """Whether `session` holds an open listen stream on the `mcp-listen` child that was told of the `current` tool set."""
    return _asked(port, "GET", f"/listening/{quote(session, safe='')}?{urlencode({'tools': current})}")


def heard(port: int | None, state: Bucket) -> Callable[[str], bool]:
    """Whether a session holds a listen stream told of the tools recorded now; never, where `port` names no child."""
    return lambda session: port is not None and listening(port, session, current(state))


def since(state: Bucket) -> float | None:
    """When the tool set last changed, None before any was recorded."""
    found = kept.load(state, STATE)
    return float(found["since"]) if found else None
