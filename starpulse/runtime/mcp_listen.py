"""The `mcp-listen` child of `serve`: it holds the agent sessions' `subscriptions/listen` streams and tells each when the
served MCP tools change, or one session alone when its own tools did.

A Claude Code session reopens no listen stream it lost, so its stream must not end with the API a deploy
replaces. The proxy in front of StarPulse sends `subscriptions/listen` to this child and every other request to `serve`,
and a reload keeps the running child while `runs_on` is unchanged. A new API posts the fingerprint of the tools it
serves (`POST /tools`), and the bridge asks `GET /listening/{session}` before it restarts a session for stale tools.

It imports no StarPulse module that serves tools, so a change to what is served never replaces it.
"""

import argparse
import asyncio
import hashlib
import json
import logging
from collections import Counter
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from importlib.metadata import version
from pathlib import Path
from typing import Any

lazy from fastmcp import FastMCP
lazy from hypercorn.asyncio import serve
lazy from hypercorn.config import Config
lazy from mcp.server.subscriptions import InMemorySubscriptionBus, ListenHandler, ServerEvent, ToolsListChanged
lazy from mcp_types import SubscriptionsListenRequestParams
lazy from starlette.requests import Request
lazy from starlette.responses import PlainTextResponse, Response

from starpulse.contracts import forwarded
from starpulse.runtime import launch
from starpulse.runtime.hold import watch_supervisor

CHILD = "mcp-listen"
#: The packages whose version change replaces a running child.
_PACKAGES = ("fastmcp", "mcp", "hypercorn", "starlette")
#: The session of the listen request being served, which its stream is filed under.
_SESSION: ContextVar[str] = ContextVar("session", default="")


class _SessionBuses:
    """The listen streams' `SubscriptionBus`, one in-memory bus per session, so one session alone can be told."""

    def __init__(self) -> None:
        self._buses: dict[str, InMemorySubscriptionBus] = {}

    def subscribe(self, listener: Callable[[ServerEvent], None]) -> Callable[[], None]:
        return self._buses.setdefault(_SESSION.get(), InMemorySubscriptionBus()).subscribe(listener)

    async def publish(self, event: ServerEvent, session: str = "") -> None:
        """Deliver `event` to `session`'s streams, or with none to every stream."""
        for name in [session] if session else list(self._buses):
            if bus := self._buses.get(name):
                await bus.publish(event)


def command(port: int) -> list[str]:
    """The `mcp-listen` child `serve` supervises, on loopback `port`."""
    return [launch.interpreter(), "-m", __name__, "--port", str(port)]


def runs_on(child: Sequence[str]) -> str:
    """A digest of what the child `child` starts runs on: this module and the source rule it refuses a caller by, the
    packages that serve it and its flags. The interpreter is left out, as each release has its own."""
    read = json.dumps([*(version(name) for name in _PACKAGES), *child[1:]]).encode()
    return hashlib.sha256(read + Path(__file__).read_bytes() + Path(forwarded.__file__).read_bytes()).hexdigest()


def app() -> Any:
    """The child's ASGI app: a FastMCP server with no tool, whose listen streams are counted by their session."""
    server = FastMCP("starpulse-listen", version="1")
    bus = _SessionBuses()
    server._mcp_server.add_request_handler("subscriptions/listen", SubscriptionsListenRequestParams, ListenHandler(bus))
    streams: Counter[str] = Counter()
    told = ""

    @server.custom_route("/tools", methods=["POST"])
    async def tools(request: Request) -> Response:
        nonlocal told
        body = await request.json()
        if not (session := body.get("session", "")):
            if body["fingerprint"] == told:
                return Response(status_code=204)
            told = body["fingerprint"]
        await bus.publish(ToolsListChanged(), session)
        return Response(status_code=204)

    @server.custom_route("/listening/{session}", methods=["GET"])
    async def listening(request: Request) -> Response:
        heard = streams[request.path_params["session"]] and request.query_params.get("tools") == told
        return Response(status_code=204 if heard else 404)

    served = server.http_app(path="/mcp", stateless_http=True, host_origin_protection=False)

    async def counted(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["path"] != "/mcp":
            await served(scope, receive, send)
            return
        headers = dict(scope["headers"])
        peer = scope["client"][0] if scope.get("client") else ""
        if not forwarded.loopback(forwarded.source(peer, headers.get(b"x-forwarded-for", b"").decode("latin-1"))):
            await PlainTextResponse("The MCP endpoint answers sessions on this host", 403)(scope, receive, send)
            return
        if headers.get(b"mcp-method") != b"subscriptions/listen":
            await served(scope, receive, send)
            return
        session = headers.get(b"x-starpulse-session", b"").decode("latin-1")
        streams[session] += 1
        _SESSION.set(session)
        try:
            await served(scope, receive, send)
        finally:
            streams[session] -= 1

    return counted


async def _serve(port: int) -> None:
    config = Config()
    config.bind = [f"127.0.0.1:{port}"]
    # a trigger that never fires leaves SIGTERM its default, ending the process: a listen stream never ends on its own, so
    # Hypercorn's graceful stop would wait on it for good, and the child holds nothing to save
    await serve(app(), config, shutdown_trigger=asyncio.Event().wait)


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(prog=CHILD, description="Hold the sessions' MCP listen streams for `serve`.")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)
    watch_supervisor()
    asyncio.run(_serve(args.port))


if __name__ == "__main__":
    main()
