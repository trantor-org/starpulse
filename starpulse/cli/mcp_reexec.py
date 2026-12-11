"""Re-exec a stdio MCP server on replaced code without the client noticing.

An exec keeps the client's pipes but not the server's protocol state, so a bare exec leaves a server that refuses every
request as "before initialization". The server therefore reads the client through a pipe it records: on a re-exec the
new process is fed every line the client sent before its first `tools/call` (whatever handshake the client made;
each request under a private id, its reply dropped), then the `tools/call` that found the code replaced, and answers
that call under its own id.
"""

import itertools
import json
import os
import sys
import threading
from collections.abc import Callable
from typing import Any

_REPLAY = "STARPULSE_MCP_REPLAY"
_SENTINEL = "starpulse-replay"


def _lines(fd: int):
    buffer = b""
    while chunk := os.read(fd, 65536):
        buffer += chunk
        *whole, buffer = buffer.split(b"\n")
        yield from whole


def _forward(client: int, feed: int, seen: dict[str, Any], replay: list[bytes]) -> None:
    for line in itertools.chain(replay, _lines(client)):
        try:
            method = json.loads(line)["method"]
        except ValueError, TypeError, KeyError:
            method = None
        if method == "tools/call":
            seen["call"] = line
        elif method and "call" not in seen:
            seen["handshake"].append(line)
        os.write(feed, line + b"\n")
    os.close(feed)


def _drop_replayed_reply(server: int, client: int) -> None:
    for line in _lines(server):
        if _SENTINEL.encode() not in line:
            os.write(client, line + b"\n")


def _private(line: bytes, number: int) -> str:
    message = json.loads(line)
    if "id" in message and "method" in message:
        message["id"] = f"{_SENTINEL}-{number}"
    return json.dumps(message)


def keep_session() -> Callable[[], bool]:
    """Route this process's stdio through recording pipes; the result re-execs it, returning only when that failed."""
    client_in, client_out = os.dup(0), os.dup(1)
    feed_read, feed = os.pipe()
    os.dup2(feed_read, 0)
    replay = json.loads(os.environ.pop(_REPLAY, "[]"))
    server_out = 1
    if replay:
        reply_read, reply_write = os.pipe()
        os.dup2(reply_write, 1)
        os.close(reply_write)
        threading.Thread(target=_drop_replayed_reply, args=(reply_read, client_out), daemon=True).start()
        server_out = os.dup(1)
    seen: dict[str, Any] = {"handshake": []}
    threading.Thread(
        target=_forward, args=(client_in, feed, seen, [line.encode() for line in replay]), daemon=True
    ).start()

    def reexec() -> bool:
        if "call" not in seen:
            return False
        lines = [_private(line, number) for number, line in enumerate(seen["handshake"])] + [seen["call"].decode()]
        os.environ[_REPLAY] = json.dumps(lines)
        os.dup2(client_in, 0)
        os.dup2(client_out, 1)
        try:
            os.execv(sys.executable, sys.orig_argv)
        except OSError:
            os.environ.pop(_REPLAY, None)
            os.dup2(feed_read, 0)
            os.dup2(server_out, 1)
        return False

    return reexec
