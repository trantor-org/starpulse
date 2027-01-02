"""The `remote-mcp` child of `serve`: the board's MCP endpoint for Claude's cloud sessions, on a loopback listener of
its own.

A tunnel that publishes it reaches it from loopback, so it grants nothing on a caller's address: every request carries
the bearer token of `STARPULSE_REMOTE_MCP_TOKEN`. It forwards each one to the Page API's own `/mcp` as a cloud
session's, so a cloud session is served what a session holding no task is, and its writes name the `claude-cloud`
harness. The forward carries the token in a header of its own: the Page API listens at a loopback address or at the one
host `serve` names, and admits a forward from the latter only by that header.

`serve` holds the listening socket, and a reload keeps the running child while `runs_on` is unchanged: the tools are the
Page API's, so a kept child serves the new release's. A replaced child leaves new connections queued on that socket and
answers what it took, so no call is refused: one the Page API has not answered within `_DRAIN_S` is answered with an
error saying its outcome is unknown.
"""

import argparse
import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import signal
import socket
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Mapping, Sequence
from importlib.metadata import version
from pathlib import Path
from typing import Any

lazy import httpx2
lazy from hypercorn.asyncio import serve
lazy from hypercorn.config import Config
lazy from starlette.applications import Starlette
lazy from starlette.requests import Request
lazy from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
lazy from starlette.routing import Route

from starpulse.contracts.requests.writer import CLOUD, CLOUD_TOKEN_ENV, CLOUD_TOKEN_HEADER
from starpulse.runtime.serving.listen import handed_socket
from starpulse.runtime.supervising import launch
from starpulse.runtime.supervising.hold import REMOTE_MCP_FD_ENV, watch_supervisor
from starpulse.views.model.backlog import BACKLOG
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
#: The seconds a stopping child gives a connection it took to send its request, before it closes the idle ones.
_FIRST_REQUEST_S = 1.0
#: The seconds a stopping child waits on the calls it took before it answers them itself, inside the 10 s `serve` gives it.
_DRAIN_S = 8.0
_CUT = (
    "StarPulse is restarting and stopped waiting for this call: its outcome is unknown. "
    "Check what it changes before calling it again."
)
#: The files under the package whose change replaces a running child, and the packages whose version does.
_SOURCES = (
    "agent_tools/client/api_client.py",
    "contracts/requests/agent_key.py",
    "contracts/requests/writer.py",
    "runtime/remote_listen/listener.py",
    "runtime/serving/listen.py",
    "runtime/supervising/hold.py",
    "views/model/backlog.py",
)
_PACKAGES = ("httpx2", "hypercorn", "starlette")


def command(port: int, served: Sequence[Any], tls: object) -> list[str]:
    """The `remote-mcp` child `serve` supervises, on loopback `port`, over the Page API listening at the socket name
    `served`, over TLS when `tls` is set."""
    host, api_port = served[:2]
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    api = f"{'https' if tls else 'http'}://{f'[{host}]' if ':' in host else host}:{api_port}"
    return [launch.interpreter(), "-m", "starpulse.runtime.remote_listen", "--port", str(port), "--api", api]


def runs_on(child: Sequence[str], tls: tuple[Path, Path] | None) -> str:
    """A digest of what the child `child` starts runs on: the sources a call passes through, the packages that serve it,
    its flags and the certificate it trusts the Page API by. The interpreter is left out, as each release has its own."""
    package = Path(__file__).parents[2]
    read = json.dumps([*(version(name) for name in _PACKAGES), *child[1:]]).encode()
    sources = b"".join((package / name).read_bytes() for name in _SOURCES)
    return hashlib.sha256(read + sources + (tls[0].read_bytes() if tls else b"")).hexdigest()


class _Cut(Exception):
    """The stopping child no longer waits."""


async def _unless_cut[T](cut: asyncio.Event, step: Awaitable[T]) -> T:
    """What `step` answers, or `_Cut` once `cut` is set while it has not."""
    running, cutting = asyncio.ensure_future(step), asyncio.ensure_future(cut.wait())
    try:
        await asyncio.wait((running, cutting), return_when=asyncio.FIRST_COMPLETED)
        if running.done():
            return running.result()
        raise _Cut
    finally:
        cutting.cancel()
        running.cancel()
        await asyncio.wait((running,))  # so its connection is free to close


def _unanswered(body: bytes) -> dict[str, Any] | None:
    """The JSON-RPC error that answers the request in `body`; None for what expects no answer."""
    try:
        asked = json.loads(body)
    except ValueError:
        return None
    if not isinstance(asked, dict) or "id" not in asked:
        return None
    return {"jsonrpc": "2.0", "id": asked["id"], "error": {"code": -32000, "message": _CUT}}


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


def app(api: str, token: str, *, environ: Mapping[str, str], cut: asyncio.Event | None = None) -> Any:
    """The child's ASGI app, answering at `/mcp` for a request carrying `token`; `environ` names the Page API's own
    token when it asks for one. Once `cut` is set, a call still waiting on the Page API is answered with an error."""
    cut = cut or asyncio.Event()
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
        body = await request.body()
        asked = client.build_request(request.method, f"{server}/mcp", content=body, headers=sent | cloud)
        try:
            answer = await _unless_cut(cut, client.send(asked, stream=True))
        except httpx2.TransportError as exc:
            logger.warning("%s: the Page API did not answer: %s", CHILD, exc)
            return PlainTextResponse("The board did not answer", 502)
        except _Cut:
            if said := _unanswered(body):
                return JSONResponse(said)
            return PlainTextResponse("StarPulse is restarting", 503)
        kept = {k: v for k, v in answer.headers.items() if k not in _HOP}
        return StreamingResponse(relayed(answer, body), answer.status_code, kept)

    async def relayed(answer: httpx2.Response, body: bytes) -> AsyncIterator[bytes]:
        chunks = answer.aiter_raw()
        try:
            while (chunk := await _unless_cut(cut, anext(chunks, None))) is not None:
                yield chunk
        except _Cut:
            # only a stream can still take an answer; the blank line first ends an event left half sent
            streams = answer.headers.get("content-type", "").startswith("text/event-stream")
            if streams and (said := _unanswered(body)):
                yield f"\r\n\r\nevent: message\r\ndata: {json.dumps(said)}\r\n\r\n".encode()
        finally:  # a caller that leaves mid-answer closes it too
            await answer.aclose()

    served = Starlette(routes=[Route("/mcp", forward, methods=["GET", "POST", "DELETE"])], lifespan=lifespan)
    served.add_middleware(_Bearer, token=token)
    return served


async def _serve(served: Any, listening: socket.socket, cut: asyncio.Event) -> None:
    """Serve `served` on `listening` until `SIGTERM` or Ctrl-C, then set `cut` after `_DRAIN_S`."""
    loop, stop = asyncio.get_running_loop(), asyncio.Event()
    for number in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(number, stop.set)
    fd = listening.detach()  # Hypercorn's from here
    config = Config()
    config.bind = [f"fd://{fd}"]
    config.backlog = BACKLOG  # Hypercorn calls `listen` with it, which would shrink the held socket's queue
    # every answer closes its connection: one left idle, a stopping child closes under the caller's next call
    config.keep_alive_max_requests = 1

    async def stopped() -> None:
        await stop.wait()
        loop.call_later(_DRAIN_S, cut.set)
        loop.remove_reader(fd)  # the next connections wait in the socket's queue for the next child
        # adr-exempt: handshake
        await asyncio.sleep(_FIRST_REQUEST_S)

    await serve(served, config, shutdown_trigger=stopped)


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(prog=CHILD, description="Serve cloud sessions' MCP endpoint for `serve`.")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--api", required=True)
    args = parser.parse_args(argv)
    if not (token := os.environ.pop(TOKEN_ENV, "")):
        parser.error(f"{TOKEN_ENV} is unset, and the endpoint is never served open")
    watch_supervisor()
    listening = handed_socket(REMOTE_MCP_FD_ENV) or socket.create_server(("127.0.0.1", args.port), backlog=BACKLOG)
    cut = asyncio.Event()
    asyncio.run(_serve(app(args.api, token, environ=os.environ, cut=cut), listening, cut))
