"""What every write route shares: the guard that refuses a request another web page may have sent or an address that may
not write, the body read, the answer and the token-guarded push."""

import functools
import time
from collections.abc import Awaitable, Callable

from anyio import from_thread
from starlette.requests import ClientDisconnect, Request
from starlette.responses import PlainTextResponse, Response

from starpulse.board.model import write_steps
from starpulse.views.adapters.inbound.api.answering import ROUTE, answer, client, on_worker
from starpulse.views.adapters.outbound import write_durations
from starpulse.views.application.commands.guard import RETRY_AFTER_S, may_write, source_refusal, write_refusal
from starpulse.views.model.encoding import encode

TaskWrite = Callable[[str, bytes], tuple[int, dict]]
Pushed = Callable[[str | None, bytes], tuple[int, dict]]

_BODY = "starpulse.body"  # in a write's scope: its `_Body`


class _Body:
    """A request's body, read by a worker thread only as much as a route asks for: a push over its limit is refused
    without the body being taken off the wire."""

    def __init__(self, request: Request) -> None:
        self._chunks = request.stream()
        self._held = bytearray()

    async def _read(self, size: int) -> bytes:
        while len(self._held) < size and (chunk := await anext(self._chunks, b"")):
            self._held += chunk
        taken = bytes(self._held[:size])
        del self._held[:size]
        return taken

    def __call__(self, size: int) -> bytes:
        return from_thread.run(self._read, size) if size > 0 else b""


def writing(work: Callable[[Request], Response | None]) -> Callable[[Request], Awaitable[Response]]:
    """`work`, which blocks, as a Starlette endpoint that runs it on a worker thread; it answers None where a deployment
    leaves the route unconfigured. A write is answered once the snapshot read after it holds what it published; every
    write observes its steps' timings in `starpulse_write_duration_seconds`, and one that takes
    `write_steps.SLOW_WRITE_S` or more logs them."""

    @functools.wraps(work)
    async def endpoint(request: Request) -> Response:
        request.scope[_BODY] = _Body(request)
        arrived = time.monotonic()

        def run() -> Response:
            try:
                with write_steps.timed(request.url.path, arrived) as steps:
                    try:
                        response = work(request)
                    except ClientDisconnect:
                        return Response(status_code=400)  # the client left mid-body; nobody reads this
            finally:
                write_durations.observe(request.scope.get(ROUTE, "other"), arrived, steps)
            if response is None:
                return PlainTextResponse("Not Found", 404)
            return response

        return await on_worker(request, run)

    return endpoint


def answered(request: Request, kind: str, body: dict, status: int) -> Response:
    """The write's answer; a 503 asks the client to send it again after `RETRY_AFTER_S`."""
    return answer(request, encode(kind, body), status, retry_after=RETRY_AFTER_S if status == 503 else None)


def _cross_site(request: Request) -> tuple[int, dict[str, str]] | None:
    headers = request.headers
    return write_refusal(headers.get("Origin"), headers.get("Host"), headers.get("Content-Type"))


def refused(request: Request) -> Response | None:
    """The refusal of a write another web page may have sent, or None; `/graphql` takes it for its POST."""
    refusal = _cross_site(request)
    return None if refusal is None else answer(request, encode("error", refusal[1]), refusal[0])


def body(request: Request, size: int) -> bytes:
    """The next `size` bytes of the request's body, read from a worker thread."""
    return request.scope[_BODY](size)


def whole(request: Request) -> bytes:
    return body(request, int(request.headers.get("Content-Length") or 0))


def written(kind: str, work: Callable[[Request], tuple[int, dict]]) -> Callable[[Request], Awaitable[Response]]:
    """`work` as a `kind` body, on a worker; `write_guard` has refused a write it must not answer before it runs."""

    def handle(request: Request) -> Response:
        status, answered_body = work(request)
        return answered(request, kind, answered_body, status)

    return writing(handle)


def whole_body(handler: TaskWrite) -> Callable[[Request], tuple[int, dict]]:
    """`handler` over the client's address and the request's whole body."""
    return lambda request: handler(client(request), whole(request))


def pushed(request: Request, kind: str, ingest: Pushed, limit: int) -> Response:
    """Answer one token-guarded push; a body over `limit` is refused unread and the connection closed, since the body
    it left cannot be skipped."""
    try:
        declared = int(request.headers.get("Content-Length") or 0)
    except ValueError:
        declared = 0
    if declared > limit:
        return answer(request, encode(kind, {"error": f"a body is at most {limit} bytes"}), 413, close=True)
    status, result = ingest(request.headers.get("Authorization"), body(request, max(declared, 0)))
    return answered(request, kind, result, status)


class WriteRefused(Exception):
    """A write the guard refused: the status and the `error` body it is answered with."""

    def __init__(self, status: int, body: dict[str, str]) -> None:
        super().__init__(status)
        self.status, self.body = status, body


async def write_guard(request: Request) -> None:
    """The one guard of every write route, a dependency of each: a write another web page may have sent, or from an
    address outside `writers`, raises `WriteRefused` before the handler reads a byte of the body."""
    refusal = _cross_site(request)
    if refusal is None and not may_write(source := client(request)):
        refusal = source_refusal("A write", source)
    if refusal is not None:
        raise WriteRefused(*refusal)


async def refuse_write(request: Request, refusal: WriteRefused) -> Response:
    return answer(request, encode("error", refusal.body), refusal.status)
