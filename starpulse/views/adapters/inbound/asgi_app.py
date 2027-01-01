"""The page as an ASGI app: the page and its assets, and every `/api` route.

Each handler is a Starlette endpoint served as a FastAPI route and runs (blocking) on a worker thread, so the handlers stay plain functions of a
request; a stream hands its frames to the event loop one at a time. A server such as Hypercorn runs the app, over
HTTP/1.1 or HTTP/2.
"""

import asyncio
import contextlib
import functools
import hashlib
import hmac
import json
import logging
import math
import mimetypes
import threading
import time
from collections.abc import AsyncIterator, Callable, Collection, MutableMapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from anyio import CancelScope, CapacityLimiter, current_time, to_thread
from fastapi import Depends, FastAPI
from opentelemetry import trace
from opentelemetry.trace import SpanKind, StatusCode
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.convertors import PathConvertor, register_url_convertor
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request as Incoming
from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse
from starlette.responses import Response as Reply
from starlette.routing import Route
from starlette.staticfiles import StaticFiles

from starpulse.agent_tools.serving.stopping import STOPPING
from starpulse.contracts.api.dto.errors import (
    DeadlineExceeded,
    NotFound,
    Refusal,
    Unavailable,
    WriteOutcomeUnknown,
)
from starpulse.contracts.api.dto.v1.shared import MethodNotAllowed
from starpulse.contracts.requests.writer import CLOUD, CLOUD_TOKEN_HEADER
from starpulse.contracts.requests.writer import HEADER as WRITER_HEADER
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.event_log.writer import client as writer_client
from starpulse.harness.model.harnesses import Harnesses
from starpulse.sessions import hook_rules
from starpulse.views.adapters.inbound.api import intake, metrics
from starpulse.views.adapters.inbound.api.answering import (
    PLACE,
    RAN,
    ROUTE,
    THREAD,
    WORKERS,
    answer,
    client,
    on_thread,
    operation_key,
    refusal_body,
    versioned,
)
from starpulse.views.adapters.inbound.api.fast_route import DocumentedApp, FastRoute
from starpulse.views.adapters.inbound.api.openapi import INTRODUCTION, swagger
from starpulse.views.adapters.inbound.api.prime import prime
from starpulse.views.adapters.inbound.api.routing import Api, api_routes
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import (
    key_guard,
    keyed_writer,
    refuse,
    refuse_locked,
    refuse_unknown,
    write_guard,
)
from starpulse.views.adapters.inbound.compression import MIN_BYTES, Gzip, accepts_gzip, gzipped_file
from starpulse.views.adapters.inbound.snapshots import Snapshots
from starpulse.views.adapters.outbound import request_durations
from starpulse.views.application.commands.guard import served_commit, write_refusal
from starpulse.views.application.commands.settings import display_choices
from starpulse.views.model import forwarded
from starpulse.views.ports.services import Services

if TYPE_CHECKING:
    from starpulse.board import NativeBoard

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from fastmcp.server.http import StarletteWithLifespan
    from starlette.types import ASGIApp, Receive, Scope, Send

    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.history.ports.task_history import TaskRecords


logger = logging.getLogger(__name__)
#: Where the agent sessions' MCP endpoint is served.
MCP_PATH = "/mcp"
_tracer = trace.get_tracer("starpulse")


#: Seconds from a request's arrival by which it is answered or ended; an event stream that opened and `/mcp` are exempt.
REQUEST_LIMIT_S = 30.0

#: Requests answered at once, each on a worker thread; the next waits for one to finish.
REQUEST_THREADS = 128

#: Further threads that only the board's own reads and writes (see `_light`) run on once the pool above is full, so
#: a pool held by slow heavy reads still answers a write and the metrics scrape.
RESERVE_THREADS = 16

#: Streams open at once; a stream past the limit is refused with a 503.
STREAM_LIMIT = 256


#: The Vite build names every file under it by its content's digest, so a new build never reuses a name.
_ASSETS = "/assets/"

#: The routes the app serves that are no JSON API route, so its OpenAPI document names none of them.
EXCLUDED = frozenset({("GET", "/api/openapi"), ("GET", "/metrics"), ("GET", "/swagger")})


_KEPT = "public, max-age=31536000, immutable"


#: The page's scripts are `text/javascript` on every host: the host's MIME table may call them `application/javascript`.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")


class _Served(PathConvertor):
    """The path of a file of the build, which has an extension: none under `/api`, which only a route answers, so a GET of
    a write answers 405, and a route that does not exist answers 404 whatever its method."""

    regex = r"(?!api/).*\.[^/]*"


register_url_convertor("served", _Served())


@functools.lru_cache(maxsize=4)
def _build_id(path: str, mtime_ns: int) -> str:
    """The digest of the built page's `index.html`, which names every chunk it loads by that chunk's digest: it changes
    exactly when the page a browser would load does. `mtime_ns` keys a rebuilt file afresh."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:12]


def page_build(static: Path) -> str | None:
    """The id of the page build `static` holds, or None while it holds none."""
    index = static / "index.html"
    try:
        return _build_id(str(index), index.stat().st_mtime_ns)
    except OSError:
        return None


#: Where `index.html` takes what its head script would otherwise ask the server for before its first read.
_BOOT = "<!--starpulse:boot-->"


def _filled(index: Path, services: Services) -> str:
    """The built page carrying `window.__boot`: Admin's display choices, the Faro collector when set, and a release's
    commit, which the page names on its requests: a release may serve a page an earlier one built."""
    boot = display_choices(services.display) | ({"faroUrl": services.faro_url} if services.faro_url else {})
    if commit := served_commit():
        boot |= {"commit": commit}
    written = json.dumps(boot).replace("<", "\\u003c")  # no text in it can close the script
    return index.read_text(encoding="utf-8").replace(_BOOT, f"<script>window.__boot={written}</script>", 1)


def streams_gauge(open_streams: int) -> str:
    name = "starpulse_streams_open"
    return f"# HELP {name} The event streams open now.\n# TYPE {name} gauge\n{name} {open_streams}\n"


def build_gauge(static: Path) -> str:
    """`starpulse_page_build_info{build}` for the id the `build` event names `static`'s build; none without a build."""
    if (build := page_build(static)) is None:
        return ""
    name = "starpulse_page_build_info"
    return f'# HELP {name} The id of the page build served.\n# TYPE {name} gauge\n{name}{{build="{build}"}} 1\n'


class _Build(StaticFiles):
    """The build's files; one under `/assets/` is kept by the browser for good, and a large script or stylesheet there is
    compressed once, not again for each page that loads."""

    async def get_response(self, path: str, scope: Scope) -> Reply:
        response = await super().get_response(path, scope)
        if not scope["path"].startswith(_ASSETS):
            return response
        response.headers["cache-control"] = _KEPT  # a 304 too
        if not isinstance(response, FileResponse) or (found := response.stat_result) is None:
            return response
        if found.st_size <= MIN_BYTES or not (response.media_type or "").startswith("text/"):
            return response
        if not accepts_gzip(Headers(scope=scope).get("accept-encoding")):
            return response
        body = await to_thread.run_sync(gzipped_file, str(response.path), found.st_mtime_ns)
        # a byte range is of the plain file, so the gzip offers none
        kept = {
            name: value for name, value in response.headers.items() if name not in ("content-length", "accept-ranges")
        }
        return Reply(body, response.status_code, kept | {"content-encoding": "gzip", "vary": "Accept-Encoding"})


_BUSY_RETRY_S = 1

#: In a request's scope: the `CancelScope` whose deadline is the request's time limit.
_LIMIT = "starpulse.limit"

#: Seconds between the log lines that say what held the workers while requests were refused.
_BUSY_LOG_S = 10.0


def _light(scope: Scope) -> bool:
    """Whether the request is one of the board's own reads and writes, which hold a thread only for a moment: any
    write under `/api`, the metrics scrape and an intake post."""
    path, method = scope["path"], scope["method"]
    return (
        path == "/metrics"
        or path.startswith("/intake/")
        or (path.startswith("/api/") and method in ("POST", "PUT", "PATCH", "DELETE"))
    )


def _client(scope: Scope) -> str:
    return next((value.decode("latin-1") for key, value in scope["headers"] if key == b"x-starpulse-client"), "")


def _is_stream(message: MutableMapping[str, Any]) -> bool:
    """Whether the `http.response.start` `message` opens an event stream, which lasts as long as its client stays."""
    return (b"content-type", b"text/event-stream") in message.get("headers", ())


def _kind(scope: Scope) -> str:
    """The method and the first two path segments (three under `/api/v1`), so a count by kind holds no id and a hostile path forges no log line."""
    segments = "/".join(scope["path"].split("/")[1 : 4 if versioned(scope["path"]) else 3])
    return f"{scope['method']} /{ascii(segments)[1:-1]}"


class _Inflight:
    """The requests being answered, counted by kind, so a refusal can say what held the workers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}
        self._logged = float("-inf")

    def enter(self, kind: str) -> None:
        with self._lock:
            self._counts[kind] = self._counts.get(kind, 0) + 1

    def leave(self, kind: str) -> None:
        with self._lock:
            if self._counts[kind] == 1:
                del self._counts[kind]
            else:
                self._counts[kind] -= 1

    def refused(self, scope: Scope) -> None:
        """Log what is in flight, at most once in `_BUSY_LOG_S`."""
        with self._lock:
            now = time.monotonic()
            if now - self._logged < _BUSY_LOG_S:
                return
            self._logged = now
            held = sorted(self._counts.items(), key=lambda kv: -kv[1])
        logger.warning(
            "request workers busy: refused %s with %d in flight: %s",
            _kind(scope),
            sum(count for _, count in held),
            ", ".join(f"{kind}={count}" for kind, count in held),
        )


class _Streams:
    """The streams open, at most `STREAM_LIMIT`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.open = 0

    def take(self) -> bool:
        with self._lock:
            if self.open >= STREAM_LIMIT:
                return False
            self.open += 1
            return True

    def give(self) -> None:
        with self._lock:
            self.open -= 1


class _Place:
    """One request's place among the streams open: taken when its handler admits it, given back once when the request
    ends, and never taken after that, so a handler left running on an abandoned thread cannot leak it."""

    def __init__(self, streams: _Streams) -> None:
        self._streams = streams
        self._lock = threading.Lock()
        self._taken = False
        self._ended = False

    def take(self) -> bool:
        with self._lock:
            if self._ended:
                return False
            if not self._taken:
                self._taken = self._streams.take()
            return self._taken

    def give(self) -> None:
        with self._lock:
            self._ended = True
            if self._taken:
                self._taken = False
                self._streams.give()


class _Admitted:
    """Refuses a request with a 503 while no request worker is free, except a `_light` one, which runs on the reserve
    while it has a thread; gives each request the `_Place` its stream would take, which it gives back whenever the
    request ends, and counts the requests in flight by kind."""

    def __init__(
        self,
        app: ASGIApp,
        workers: CapacityLimiter,
        reserve: CapacityLimiter,
        streams: _Streams,
        inflight: _Inflight,
    ) -> None:
        self.app, self._workers, self._reserve, self._streams, self._inflight = app, workers, reserve, streams, inflight

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        pool = self._workers
        if not pool.available_tokens and _light(scope):
            pool = self._reserve
        if not pool.available_tokens:
            self._inflight.refused(scope)
            busy = refusal_body(503, Unavailable(error="too many requests in flight; retry shortly"))
            headers = {"content-type": "application/json", "cache-control": "no-store"}
            await Reply(busy, 503, {**headers, "retry-after": str(_BUSY_RETRY_S)})(scope, receive, send)
            return
        place = scope[PLACE] = _Place(self._streams)
        scope[WORKERS] = pool
        kind = _kind(scope)
        self._inflight.enter(kind)
        try:
            await self.app(scope, receive, send)
        finally:
            place.give()
            if (running := scope.get(THREAD)) is None or running.done():
                self._inflight.leave(kind)
            else:  # past its time limit, the request is over while its thread still holds a worker
                running.add_done_callback(lambda _: self._inflight.leave(kind))


def _past_limit(scope: Scope) -> Reply:
    # what runs for the request on a thread runs on, so a write is never said to have failed
    refusal = DeadlineExceeded() if scope["method"] in ("GET", "HEAD") else WriteOutcomeUnknown()
    body = refusal_body(refusal.status, refusal)
    return Reply(body, refusal.status, {"content-type": "application/json", "cache-control": "no-store"})


class _Limited:
    """Answers or ends a request `seconds` after it arrived. One not yet answered is told so: a read with a 504, a write
    that its outcome is unknown. One whose response started is left unfinished, which ends it. An event stream that
    opened has no limit."""

    def __init__(self, app: ASGIApp, seconds: float) -> None:
        self.app, self._seconds = app, seconds
        self.expired = False  # whether the limit ended the request this last answered

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = False
        with CancelScope(deadline=current_time() + self._seconds) as limit:
            scope[_LIMIT] = limit

            async def answering(message: MutableMapping[str, Any]) -> None:
                nonlocal started
                if message["type"] == "http.response.start":
                    started = True
                    if _is_stream(message):
                        limit.deadline = math.inf
                await send(message)

            await self.app(scope, receive, answering)
        self.expired = limit.cancel_called
        if limit.cancelled_caught and not started:
            await _past_limit(scope)(scope, receive, send)


class _Waits:
    """Lets a request of its route run `seconds` past the time limit, which its handler may wait on another process."""

    def __init__(self, app: ASGIApp, seconds: float) -> None:
        self.app, self._seconds = app, seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope[_LIMIT].deadline += self._seconds
        await self.app(scope, receive, send)


class _Traced:
    """Opens a server span for each request of its route, from the request's arrival to the last byte sent, and gives
    it the queue (the wait for a worker thread), compute (the answer built) and write (the answer sent) it passed
    through as children."""

    def __init__(self, app: ASGIApp, route: str, workers: CapacityLimiter, streams: _Streams) -> None:
        self.app, self._route, self._workers, self._streams = app, route, workers, streams

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        arrived = time.time_ns()
        marks: dict[str, int] = {}
        scope[RAN] = lambda: marks.setdefault("ran", time.time_ns())
        scope[ROUTE] = self._route
        method = scope["method"]
        attributes = {
            "http.request.method": method,
            "http.route": self._route,
            "starpulse.workers_busy": self._workers.borrowed_tokens + 1,  # this one is busy
            "starpulse.streams_open": self._streams.open,
            "starpulse.caller": request_durations.caller(_client(scope)),
        }
        with _tracer.start_as_current_span(
            f"{method} {self._route}", kind=SpanKind.SERVER, start_time=arrived, attributes=attributes
        ) as span:

            async def answering(message: MutableMapping[str, Any]) -> None:
                if message["type"] == "http.response.start":
                    marks["computed"] = time.time_ns()
                    marks["status"] = message["status"]
                    span.set_attribute("starpulse.stream", _is_stream(message))
                    if message["status"] >= 500:
                        span.set_status(StatusCode.ERROR)
                await send(message)

            try:
                await self.app(scope, receive, answering)
            except Exception as crash:
                # Starlette sends a crash's 500 outside this span. A pool timeout keeps no status: it is the timeout.
                if "computed" not in marks and not isinstance(crash, PoolTimeout):
                    span.set_attribute("http.response.status_code", 500)
                raise
            finally:  # a write that fails on a closed socket is the slow one most worth the span
                if (limit := scope.get(_LIMIT)) is not None and limit.cancel_called:
                    # a request ended at its limit keeps no status code: the timeouts count it, the latency does not
                    span.set_attribute("starpulse.past_limit", True)
                    span.set_status(StatusCode.ERROR)
                    logger.warning("request ended at its time limit: %s %s", method, self._route)
                elif "status" in marks:
                    span.set_attribute("http.response.status_code", marks["status"])
                ran, computed, ended = marks.get("ran"), marks.get("computed"), time.time_ns()
                for phase, began, finished in (
                    ("queue", arrived, ran),
                    ("compute", ran, computed),
                    ("write", computed, ended),
                ):
                    if began is not None and finished is not None:
                        _tracer.start_span(phase, start_time=began).end(end_time=finished)


class _Observed:
    """Observes each read of its route in `starpulse_request_duration_seconds`, from the request's arrival to the last
    byte sent; an event stream lasts as long as its client stays, so none is observed."""

    def __init__(self, app: ASGIApp, route: str, params: frozenset[str]) -> None:
        self.app, self._route, self._params = app, route, params

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = time.monotonic()
        client = _client(scope)
        streaming = False

        async def answering(message: MutableMapping[str, Any]) -> None:
            nonlocal streaming
            if message["type"] == "http.response.start":
                streaming = _is_stream(message)
            await send(message)

        try:
            await self.app(scope, receive, answering)
        finally:
            seconds = time.monotonic() - started
            if not streaming:
                request_durations.observe(self._route, self._params, scope.get("query_string", b""), client, seconds)


class PageApp:
    """The ASGI app of the page: `api` are the routes under `/api` (one module a resource, mounted together), `metrics`
    the routes beside them (the scrape and the intake) and the rest is the build's static files."""

    def __init__(
        self,
        api: list[ApiRoute],
        metrics: list[ApiRoute],
        static: Path,
        flows: Collection[str],
        seams: Api | None = None,
        mcp: StarletteWithLifespan | None = None,
        cloud_token: str = "",
    ) -> None:
        self._mcp = mcp
        self._cloud_token = cloud_token.encode()
        self._flows = flows
        self._files = _Build(directory=static, check_dir=False)
        self._index = static / "index.html"
        self._workers = CapacityLimiter(REQUEST_THREADS)
        self._reserve = CapacityLimiter(RESERVE_THREADS)
        self._inflight = _Inflight()
        self._frames = CapacityLimiter(
            math.inf
        )  # a stream's wait for its next frame is a thread the limit above counts
        self._streams = _Streams()
        self._stream_scopes: set[CancelScope] = set()  # what each open page stream waits in, so a stop can end it
        self._listen_scopes: set[CancelScope] = set()  # and each agent's listen, which the drain would wait for
        self._stopping = asyncio.Event()  # an answer closes its connection, and no agent call is begun
        self._streams_ended = asyncio.Event()  # no page stream goes on
        # requests the app has taken and not yet started answering, each by the name a stop's warning gives it;
        # `end_streams` ends a stream among them
        self._running: dict[object, str] = {}
        self._quiet = asyncio.Event()
        self._quiet.set()
        self._limit_s = REQUEST_LIMIT_S
        # In match order: `/api`, `/metrics` and `/intake` first, the pages, and the files last, since a request a route matches
        # by path alone is that route's 405 only while no later route matches it in full; a path under `/api` no route names
        # reaches no file (`_Served`) and is a 404.
        table = [
            *(self._route(route, "/api") for route in api),
            *(self._route(route, "") for route in metrics),
            *(Route(path, self._page, methods=["GET"]) for path in ("/", "/board", "/runs")),
            Route("/swagger", swagger, methods=["GET"]),
            Route("/flow/{flow}", self._flow, methods=["GET"]),
            Route("/{path:served}", self._file, methods=["GET"]),
        ]
        admitted = Middleware(
            _Admitted, workers=self._workers, reserve=self._reserve, streams=self._streams, inflight=self._inflight
        )
        self._app = DocumentedApp(
            routes=table,
            middleware=[Middleware(Gzip), admitted],
            lifespan=self._scrape_rendered,
            title="StarPulse API",
            version="1",
            description=INTRODUCTION,
            servers=[{"url": "/"}],
            openapi_url=None,
            docs_url=None,
            redoc_url=None,
            telemetry={
                "tracing": False,
                "metrics": False,
                "logs": False,
            },  # `_Traced` and `_Observed` are the page's own
        )
        self._app.add_exception_handler(Refusal, refuse)
        self._app.add_exception_handler(OperationalError, refuse_locked)
        self._app.add_exception_handler(writer_client.WriteOutcomeUnknown, refuse_unknown)
        self._app.add_exception_handler(HTTPException, _plain_refusal)  # FastAPI's own would answer JSON
        self._app.state.api = seams  # what the read endpoints take their seams from
        self._app.state.workers = self._workers  # and the threads they run on
        self._app.state.pump = self.pump  # and a stream writes its frames through this

    def prime(self) -> None:
        """Answer the page's opening reads once, so the first viewer of a server just started waits for no set-up."""
        prime(self._app.state.api)

    @contextlib.asynccontextmanager
    async def _scrape_rendered(self, _: FastAPI) -> AsyncIterator[None]:
        # the server accepts only after this: a replacement child's first scrape reads this render, never every gauge cold
        # an uncached exposition renders per scrape, so a render here would be thrown away
        if (seams := self._app.state.api) is not None and seams.services.scrape_cache_s:
            try:
                await to_thread.run_sync(seams.exposition)
            except Exception:  # a gauge that fails fails its scrape, as before, never the child's start
                logger.exception("StarPulse: the first /metrics render failed")
        # the same for the OpenAPI document: built on first use, it cost the new child about 2 s of its interpreter
        # in the seconds after it accepted, to every request it answered then
        if seams is None or seams.services.prerenders_document:
            await to_thread.run_sync(self._app.rendered)
        async with self._mcp.lifespan(self._mcp) if self._mcp is not None else contextlib.nullcontext():
            yield

    @property
    def fastapi(self) -> DocumentedApp:
        return self._app

    @property
    def open_streams(self) -> int:
        return self._streams.open

    @property
    def running(self) -> list[str]:
        """The requests a stop still waits for."""
        return list(self._running.values())

    async def __call__(self, scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        held = object()
        self._running[held] = _named(scope)  # from the app's entry: a request taken before its endpoint counts too
        self._quiet.clear()

        async def closing(message: MutableMapping[str, Any]) -> None:
            # a stopping server still answers on a connection a client kept: closing it with that answer sends the next
            # request to the next server. HTTP/2 forbids the header
            if (
                message["type"] == "http.response.start"
                and self._stopping.is_set()
                and scope["http_version"].startswith("1.")
            ):
                message = {**message, "headers": [*message.get("headers", ()), (b"connection", b"close")]}
            await send(message)

        def started() -> None:
            # a response's start is what a stop waits for; a stream's body goes on after it, as before the count moved
            if self._running.pop(held, None) is not None and not self._running:
                self._quiet.set()

        try:
            await self._answer(scope, receive, closing, started)
        finally:
            started()

    async def _answer(
        self, scope: MutableMapping[str, Any], receive: Any, send: Any, started: Callable[[], None]
    ) -> None:
        if self._mcp is not None and scope["path"] == MCP_PATH:
            await self._agents(scope, receive, send)
            return
        body_done, dropping = False, None

        async def counted() -> MutableMapping[str, Any]:
            nonlocal body_done
            message = await receive()
            body_done = message["type"] != "http.request" or not message.get("more_body", False)
            return message

        async def drop() -> None:
            while not body_done:
                await counted()

        async def answering(message: MutableMapping[str, Any]) -> None:
            nonlocal dropping
            if message["type"] == "http.response.start" and not body_done and dropping is None:
                dropping = asyncio.ensure_future(drop())  # a body left unread stalls Hypercorn's end of the response
            await send(message)
            if message["type"] == "http.response.start":
                started()

        limited = _Limited(self._app, self._limit_s)
        try:
            await limited(scope, counted, answering)
        finally:
            if dropping is not None:
                if limited.expired:
                    dropping.cancel()  # past the limit, a client still sending holds nothing up
                else:
                    await dropping

    def _cloud_forward(self, headers: Headers) -> bool:
        """Whether the remote listener forwarded the request: it carries the remote token and names the cloud writer
        alone, so what is admitted by this is served as a cloud session."""
        sent = headers.get(CLOUD_TOKEN_HEADER, "").encode("latin-1")  # the bytes as they came
        known = bool(self._cloud_token) and hmac.compare_digest(sent, self._cloud_token)
        return known and headers.getlist(WRITER_HEADER) == [CLOUD]

    async def _agents(self, scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        """The agent sessions' MCP: its tools run commands in a checkout, so a caller off this host, the remote listener's
        forward aside, and a page another site served (as `write_guard` refuses for a write) are refused before it, as is
        one whose agent key is bad or names another session than it says it is."""
        request = Incoming(scope)
        source = client(request)
        refused: Reply | None = None
        if not forwarded.loopback(source) and not self._cloud_forward(request.headers):
            named = source or "an unknown address"
            refused = PlainTextResponse(f"The MCP endpoint answers sessions on this host, not {named}", 403)
        elif request.method == "POST" and (
            found := write_refusal(
                request.headers.get("origin"), request.headers.get("host"), request.headers.get("content-type")
            )
        ):
            refused = PlainTextResponse(found.model.error, found.status)
        if refused is None:
            refused = _other_session(request)
        if refused is not None:
            await refused(scope, receive, send)
            return
        assert self._mcp is not None
        # nothing past here can format the token
        token = CLOUD_TOKEN_HEADER.lower().encode()
        scope["headers"] = [(name, value) for name, value in scope["headers"] if name != token]
        scope[STOPPING] = self._stopping
        if request.headers.get("mcp-method") == "subscriptions/listen":
            await self._listen(self._mcp, scope, receive, send)
            return
        await self._mcp(scope, receive, send)

    async def _listen(self, mcp: ASGIApp, scope: Scope, receive: Receive, send: Send) -> None:
        # a listen stream lasts until its client leaves, so a stop ends it: the client listens again on the next server
        begun = False

        async def answering(message: MutableMapping[str, Any]) -> None:
            nonlocal begun
            begun = True
            await send(message)

        with CancelScope() as listening:
            self._listen_scopes.add(listening)
            if self._stopping.is_set():
                listening.cancel()
            try:
                await mcp(scope, receive, answering)
            finally:
                self._listen_scopes.discard(listening)
        if not listening.cancelled_caught:
            return
        if begun:
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        else:
            await PlainTextResponse("StarPulse is stopping: listen again.", 503)(scope, receive, send)

    def begin_stop(self) -> None:
        """Close each connection with its next answer and end the agent calls and listens; page streams go on."""
        self._stopping.set()
        for scope in list(self._listen_scopes):
            scope.cancel()

    async def end_streams(self) -> None:
        """End every open page stream and any asked for later."""
        self._streams_ended.set()
        for scope in list(self._stream_scopes):
            scope.cancel()

    async def drained(self, timeout: float) -> bool:
        """Wait up to `timeout` seconds for every request being answered to be done; whether they all were."""
        try:
            # adr-exempt: handshake
            await asyncio.wait_for(self._quiet.wait(), timeout)
        except TimeoutError:
            return False
        return True

    async def pump(self, frames: Any) -> AsyncIterator[bytes]:
        """`frames` as they are made, each wait on a thread of its own: it ends with the stream or on a stop."""
        while not self._streams_ended.is_set():
            with CancelScope() as waiting:
                self._stream_scopes.add(waiting)
                try:
                    frame = await to_thread.run_sync(next, frames, None, abandon_on_cancel=True, limiter=self._frames)
                finally:
                    self._stream_scopes.discard(waiting)
            if waiting.cancelled_caught or frame is None:
                return
            yield frame

    def _route(self, route: ApiRoute, prefix: str) -> FastRoute:
        """`route` as a FastAPI route at its own path; each request but a stream's is a span, and a read is observed
        in the request-duration histogram, under `prefix` and its path template. A write under `/api` has the one write
        guard, and a read under it refuses a bad agent key; the token-guarded intakes beside it answer to their own."""
        at = route.path
        traced = Middleware(_Traced, route=prefix + at, workers=self._workers, streams=self._streams)
        match route:
            case ReadRoute(_, handler, params, op):
                declared = op and op._replace(query=tuple(sorted(params)))
                listed = ("GET", prefix + at) not in EXCLUDED
                # a route the OpenAPI document leaves out keeps its bare path, so the latency table drops it
                label = operation_key("GET", prefix + at) if listed else prefix + at
                observed = Middleware(_Observed, route=label, params=params)
                return FastRoute(
                    prefix + at,
                    handler,
                    op=declared,
                    methods=["GET"],
                    dependencies=[Depends(key_guard)] if prefix else [],
                    middleware=[observed, traced],
                    include_in_schema=listed,
                )
            case WriteRoute(_, methods, handler, op, wait_s):
                guard = [Depends(write_guard)] if prefix else []  # `prefix` is `/api`: the intake answers to its own
                return FastRoute(
                    prefix + at,
                    handler,
                    op=op,
                    methods=list(methods),
                    dependencies=guard,
                    middleware=[traced, Middleware(_Waits, seconds=wait_s)],
                )

    async def _page(self, request: Incoming) -> Reply:
        api: Api | None = request.app.state.api
        if api is None or not self._index.is_file():
            return await self._files.get_response("index.html", request.scope)
        try:
            page = await on_thread(request.scope, self._workers, lambda: _filled(self._index, api.services))
        except (
            OperationalError
        ):  # a busy settings store: the page as built still loads, and asks for what this would carry
            return await self._files.get_response("index.html", request.scope)
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})  # what it carries changes between builds

    async def _flow(self, request: Incoming) -> Reply:
        flow = request.path_params["flow"]
        if flow == "board" or flow not in self._flows:
            return _not_found()
        return await self._page(request)

    async def _file(self, request: Incoming) -> Reply:
        return await self._files.get_response(request.path_params["path"], request.scope)


def _other_session(request: Incoming) -> Reply | None:
    """The refusal of an MCP request whose agent key is bad, or names a session its session header does not."""
    try:
        key = keyed_writer(request)
    except Refusal as refusal:
        return PlainTextResponse(refusal.model.error, refusal.status)
    named = request.headers.get(hook_rules.SESSION_HEADER, "").strip()
    if key and named and not named.startswith("${env:") and named != key.rpartition(":")[2]:
        return PlainTextResponse("The agent key names another session than the one this call says it is", 403)
    return None


def _named(scope: MutableMapping[str, Any]) -> str:
    # each part a client sent is escaped, so it forges no log line; the query is left out, as it can hold a secret
    headers = dict(scope["headers"])
    sent = [
        scope["path"],
        *(headers[name].decode("latin-1") for name in (b"mcp-method", b"mcp-name") if name in headers),
    ]
    return " ".join([scope["method"], *(ascii(part)[1:-1] for part in sent)])


async def _plain_refusal(request: Incoming, refusal: Exception) -> Reply:
    assert isinstance(refusal, HTTPException)
    if refusal.status_code in (204, 304):
        return Reply(status_code=refusal.status_code, headers=refusal.headers)
    path = request.url.path
    if versioned(path) and refusal.status_code in (404, 405):  # the router's own two
        cause = MethodNotAllowed() if refusal.status_code == 405 else NotFound(error="Not Found")
        reply = answer(request, refusal_body(refusal.status_code, cause), refusal.status_code)
        reply.headers.update(refusal.headers or {})
        return reply
    return PlainTextResponse(refusal.detail, refusal.status_code, refusal.headers)


def _not_found() -> Reply:
    return PlainTextResponse("Not Found", 404)


def page_app(
    feed: BoardFeed,
    snapshots: Snapshots,
    static: Path,
    history: TaskRecords,
    board: NativeBoard,
    services: Services = Services(),
    clock: Callable[[], float] = time.time,
    mcp: StarletteWithLifespan | None = None,
    stop: StopEvent | None = None,
    cloud_token: str = "",
) -> PageApp:
    """The Page API over `feed`, serving the snapshot and deltas the Board writer stored (`snapshots`), and `mcp`, the
    agent sessions' MCP endpoint, at `/mcp`, which answers this host and the remote listener's forward, known by
    `cloud_token`. Its streams hear of an account that goes down or comes back until `stop`."""
    services = replace(services, harnesses=services.harnesses or Harnesses((), {}))
    # the rows are read here, so the follow calls again after a failed read; no wait, so a slow page holds no writer
    if accounts := services.accounts:
        accounts.follow(lambda: snapshots.announce("accounts", {"records": accounts.records()}, 0), stop or StopEvent())

    app: PageApp  # bound below: the gauge reads it when /metrics is scraped
    api = Api(
        feed,
        history,
        snapshots,
        board,
        services,
        clock=clock,
        build=lambda: page_build(static),
        page_gauge=lambda: build_gauge(static) + streams_gauge(app.open_streams),
    )
    app = PageApp(
        api_routes(api),
        [*metrics.routes, *intake.routes],
        static,
        feed.machines.keys(),
        api,
        mcp,
        cloud_token,
    )
    return app
