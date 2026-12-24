"""What the `/api` endpoints share: the response a body becomes, the worker thread a blocking read runs on, and the
seams and client address an endpoint takes from its request."""

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable, MutableMapping
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs

from anyio import CapacityLimiter, to_thread
from pydantic import BaseModel, ValidationError
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import compile_path

from starpulse.contracts import forwarded
from starpulse.contracts.api.dto.v1 import Internal, error_response
from starpulse.contracts.refusals import ApiError
from starpulse.views.adapters.inbound.compression import Encoded, accepts_gzip
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api

logger = logging.getLogger(__name__)

PLACE = "starpulse.place"  # in a request's scope: its place among the streams open
WORKERS = (
    "starpulse.workers"  # in a request's scope: the limiter of the threads it runs on, the reserve for a light one
)
ROUTE = "starpulse.route"  # in a traced request's scope: its route template, the label a metric may carry
RAN = "starpulse.ran"  # in a traced request's scope: what its worker thread calls once it has the request
THREAD = "starpulse.thread"  # in a request's scope: the task of the worker thread it was last given


def operation_key(method: str, template: str) -> str:
    """The route as the OpenAPI document names it, `METHOD /path`: `template` without its converters."""
    return f"{method} {compile_path(template)[1]}"


def _nothing() -> None:
    pass


def versioned(path: str) -> bool:
    """Whether `path` is under `/api/v1`."""
    return f"{path}/".startswith("/api/v1/")


def refusal_body(path: str, status: int, refusal: ApiError) -> bytes:
    """`refusal` as the request for `path` under `status` is sent it: AIP-193's shape under `/api/v1`, else the flat one."""
    if versioned(path):
        return error_response(status, refusal).model_dump_json(exclude_none=True).encode()
    return refusal.__pydantic_serializer__.to_json(refusal, by_alias=True, exclude_unset=True)


def seams(request: Request) -> Api:
    """The seams the app's routes are made over."""
    return request.app.state.api


def target(request: Request) -> str:
    """The path as the client sent it, still percent-encoded: a route decodes what it takes from it."""
    raw = request.scope.get("raw_path")
    return raw.decode("ascii", "replace") if raw else request.scope["path"]


def query(request: Request) -> dict[str, list[str]]:
    """The values the request's query string names, by name; a blank or valueless parameter is kept, to be refused."""
    return parse_qs(request.url.query, keep_blank_values=True)


def client(request: Request) -> str:
    """The address a write is judged by (`contracts.forwarded.source`)."""
    return forwarded.source(request.client.host if request.client else "", request.headers.get("x-forwarded-for", ""))


def answer(
    request: Request,
    body: bytes | Encoded,
    status: int = 200,
    cache: str = "no-store",
    content_type: str = "application/json",
    retry_after: int | None = None,
    close: bool = False,
) -> Response:
    """`body` as `request` is answered: JSON unless told otherwise; an `Encoded` body is sent as the gzip it already
    holds to a page that accepts gzip, and any other is left to the `Gzip` middleware. `retry_after` is the seconds a
    refused client is asked to wait; `close` ends the connection after the answer, since a request body was left unread."""
    headers = {"content-type": content_type, "cache-control": cache}
    if isinstance(body, Encoded):
        gzipped = body.gzipped if accepts_gzip(request.headers.get("accept-encoding")) else None
        body = body.body if gzipped is None else gzipped
        if gzipped is not None:
            headers["content-encoding"] = "gzip"
    if retry_after is not None:
        headers["retry-after"] = str(retry_after)
    if close and request.scope["http_version"] != "2":  # HTTP/2 has no connection header, and a stream ends alone
        headers["connection"] = "close"
    if request.method == "HEAD":
        return Response(b"", status, headers | {"content-length": str(len(body))})
    return Response(body, status, headers)


def _built[T](request: Request, work: Callable[[], T]) -> T | Response:
    """What `work` returns, once the timing knows the request has it; a body its model refuses is a logged 500, since
    the page reads only what a model names."""
    request.scope.get(RAN, _nothing)()
    try:
        return work()
    except ValidationError:
        logger.exception("StarPulse: %s %s built a body its model refuses", request.method, request.url.path)
        if versioned(request.url.path):
            return answer(request, refusal_body(request.url.path, 500, Internal()), 500)
        return answer(request, encode("error", {"error": "the server built a body its contract refuses"}), 500)


#: The threads requests are on: each is kept while it runs, though its request may have ended.
_on_threads: set[asyncio.Task[Any]] = set()


async def on_thread[T](scope: MutableMapping[str, Any], limiter: CapacityLimiter, work: Callable[[], T]) -> T:
    """Run `work` for the request of `scope` on a worker thread of `limiter`. A request that is cancelled is let go at
    once, while the thread keeps its place in `limiter` until `work` returns."""
    running = scope[THREAD] = asyncio.ensure_future(to_thread.run_sync(work, limiter=limiter))
    _on_threads.add(running)
    running.add_done_callback(_on_threads.discard)
    return await asyncio.shield(running)


async def on_worker(request: Request, work: Callable[[], Response]) -> Response:
    """Run `work` for `request` on a worker thread."""
    limiter = request.scope.get(WORKERS, request.app.state.workers)
    return await on_thread(request.scope, limiter, lambda: _built(request, work))


def reading(work: Callable[[Request], Response]) -> Callable[[Request], Awaitable[Response]]:
    """`work`, which blocks, as a Starlette endpoint that runs it on a worker thread."""

    @functools.wraps(work)
    async def endpoint(request: Request) -> Response:
        return await on_worker(request, lambda: work(request))

    return endpoint


def answers(
    kind: str, status: Callable[[Any], int] = lambda _: 200
) -> Callable[[Callable[[Request], BaseModel | Encoded]], Callable[[Request], Awaitable[Response]]]:
    """The decorated read, which returns a `kind` model (or one `Encoded` already) and raises its refusals, as an
    endpoint on a worker thread, answered with the `status` of what it returned."""

    def decorate(work: Callable[[Request], BaseModel | Encoded]) -> Callable[[Request], Awaitable[Response]]:
        @functools.wraps(work)
        def handle(request: Request) -> Response:
            made = work(request)
            body = made if isinstance(made, Encoded) else encode(kind, made)
            return answer(request, body, status(made))

        return reading(handle)

    return decorate
