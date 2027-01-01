"""The `remote-mcp` child of `serve`: the board's MCP endpoint for Claude's cloud sessions, on a loopback listener of
its own.

A tunnel that publishes it reaches it from loopback, so it grants nothing on a caller's address: every request carries
the bearer token of `STARPULSE_REMOTE_MCP_TOKEN`. It forwards each one to the Page API's own `/mcp` as a cloud
session's, so a cloud session is served what a session holding no task is, and its writes name the `claude-cloud`
harness. The forward carries the token in a header of its own: the Page API listens at a loopback address or at the one
host `serve` names, and admits a forward from the latter only by that header.
"""

import argparse
import asyncio
import contextlib
import hmac
import logging
import os
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from typing import Any

lazy import httpx2
lazy from hypercorn.asyncio import serve
lazy from hypercorn.config import Config
lazy from starlette.applications import Starlette
lazy from starlette.requests import Request
lazy from starlette.responses import PlainTextResponse, Response, StreamingResponse
lazy from starlette.routing import Route

from starpulse.contracts.requests.writer import CLOUD, CLOUD_TOKEN_ENV, CLOUD_TOKEN_HEADER
from starpulse.runtime.supervising import launch
from starpulse.runtime.supervising.hold import watch_supervisor
lazy from starpulse.agent_tools.client import api_client

logger = logging.getLogger(__name__)

CHILD = "remote-mcp"
TOKEN_ENV = CLOUD_TOKEN_ENV
#: The request headers forwarded beside MCP's own `mcp-*`. None says who the caller is, which only this listener does.
_SENT = frozenset({"accept", "content-type", "last-event-id", "user-agent"})
#: The answer's headers that describe one connection, which this listener's own states for itself.
_HOP = frozenset({"connection", "content-length", "date", "keep-alive", "server", "transfer-encoding"})
#: The seconds to reach the Page API. A tool call may take any time to answer, as it does for a session on the host.
_CONNECT_S = 10.0


def command(port: int, served: Sequence[Any], tls: object) -> list[str]:
    """The `remote-mcp` child `serve` supervises, on loopback `port`, over the Page API listening at the socket name
    `served`, over TLS when `tls` is set."""
    host, api_port = served[:2]
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    api = f"{'https' if tls else 'http'}://{f'[{host}]' if ':' in host else host}:{api_port}"
    return [launch.interpreter(), "-m", "starpulse.runtime.remote_listen", "--port", str(port), "--api", api]


class _Bearer:
    """Answers 401 to every request that does not carry the token, before any of it is forwarded."""

    def __init__(self, app: Any, token: str) -> None:
        self._app, self._sent = app, f"Bearer {token}".encode()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = scope["headers"]
            if not hmac.compare_digest(dict(headers).get(b"authorization", b""), self._sent):
                await PlainTextResponse("Unauthorized", 401, {"WWW-Authenticate": "Bearer"})(scope, receive, send)
                return
            # nothing past here can format the token
            scope["headers"] = [(name, value) for name, value in headers if name != b"authorization"]
        await self._app(scope, receive, send)


def app(api: str, token: str, *, environ: Mapping[str, str]) -> Any:
    """The child's ASGI app, answering at `/mcp` for a request carrying `token`; `environ` names the Page API's own
    token when it asks for one."""
    server = api_client.server_url(api, environ)
    # the cloud harness has no session, so it alone is the writer; bytes, so the token goes exactly as it came
    named = api_client.auth(server, {"STARPULSE_HARNESS": CLOUD}) | {CLOUD_TOKEN_HEADER: token}
    cloud = {name.encode(): value.encode() for name, value in named.items()}
    # no connection is kept: each call reaches the Page API child that now answers the socket, never one a reload retired
    # the call stays on this host: a proxy the environment names would be handed the token
    client = httpx2.AsyncClient(
        trust_env=False,
        verify=api_client.tls(),
        timeout=httpx2.Timeout(None, connect=_CONNECT_S),
        limits=httpx2.Limits(max_keepalive_connections=0),
    )

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncGenerator[None]:
        async with client:
            yield

    async def forward(request: Request) -> Response:
        sent = {
            k.encode(): v.encode("latin-1")  # the bytes as they came
            for k, v in request.headers.items()
            if k in _SENT or k.startswith("mcp-")
        }
        asked = client.build_request(
            request.method, f"{server}/mcp", content=await request.body(), headers=sent | cloud
        )
        try:
            answer = await client.send(asked, stream=True)
        except httpx2.TransportError as exc:
            logger.warning("%s: the Page API did not answer: %s", CHILD, exc)
            return PlainTextResponse("The board did not answer", 502)
        kept = {k: v for k, v in answer.headers.items() if k not in _HOP}
        return StreamingResponse(relayed(answer), answer.status_code, kept)

    async def relayed(answer: httpx2.Response) -> AsyncIterator[bytes]:
        try:
            async for chunk in answer.aiter_raw():
                yield chunk
        finally:  # a caller that leaves mid-answer closes it too
            await answer.aclose()

    served = Starlette(routes=[Route("/mcp", forward, methods=["GET", "POST", "DELETE"])], lifespan=lifespan)
    served.add_middleware(_Bearer, token=token)
    return served


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(prog=CHILD, description="Serve cloud sessions' MCP endpoint for `serve`.")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--api", required=True)
    args = parser.parse_args(argv)
    if not (token := os.environ.pop(TOKEN_ENV, "")):
        parser.error(f"{TOKEN_ENV} is unset, and the endpoint is never served open")
    watch_supervisor()
    config = Config()
    config.bind = [f"127.0.0.1:{args.port}"]
    asyncio.run(serve(app(args.api, token, environ=os.environ), config))
