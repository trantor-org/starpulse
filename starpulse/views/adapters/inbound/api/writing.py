"""What every write route shares: the guard that refuses a request another web page may have sent or an address that may
not write, the body read, the answer and the token-guarded push."""

import functools
import hashlib
import json
import re
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from anyio import from_thread
from opentelemetry import trace
from pydantic import BaseModel
from pydantic_core import from_json
from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect, Request
from starlette.responses import PlainTextResponse, Response

from starpulse.board.model import write_steps
from starpulse.board.model.writes import ANONYMOUS, OPERATOR
from starpulse.contracts.api._base import REQUEST_ID_MAX
from starpulse.contracts.api.dto.errors import (
    ApiError,
    BadAgentKey,
    BodyTooLarge,
    InvalidBody,
    Refusal,
    SkillRefusal,
    StoreMigrating,
    SwitchUnconfirmed,
    Unprocessable,
    WriteOutcomeUnknown,
    relayed,
)
from starpulse.contracts.requests import agent_key
from starpulse.contracts.requests.writer import HEADER, writing_as
from starpulse.views.adapters.inbound.api.answering import (
    ROUTE,
    answer,
    client,
    on_worker,
    operation_key,
    query,
    refusal_body,
)
from starpulse.views.adapters.outbound import write_durations
from starpulse.views.application.commands.guard import (
    RETRY_AFTER_S,
    checked,
    client_commit,
    may_write,
    signed,
    source_refusal,
    write_refusal,
)
from starpulse.views.application.commands.replays import Replays
from starpulse.views.model.encoding import encode
from starpulse.views.model.machine_shape import BOARD

Pushed = Callable[[str | None, bytes], tuple[int, dict]]

_BODY = "starpulse.body"  # in a write's scope: its `_Body`
_WHOLE = "starpulse.whole"  # in a write's scope: its whole body, once read
_BOARD_WRITE = re.compile(r"/api/v1/(task|doc|milestone|incident)s(?=$|[/:])")
_BOARD_MOVE = f"/api/v1/machines/{BOARD}:transition"
_READ_AHEAD_BYTES = 64 * 1024  # far over a board write's body


def _count_refused(request: Request, refused: ApiError) -> None:
    """Write the `board_refusal` line of a refused board write to stderr, bare so a log query parses it as JSON: its
    gate, the broken rule's key, else the refusal's code, and the task; never the refusal's text, which can quote a
    title. Nothing for a read, a write of no board item or a 5xx, which is no judgement of the write."""
    path, task = request.url.path, ""
    if request.method == "GET" or refused.status >= 500:
        return
    if path == _BOARD_MOVE:
        gate, task = "edit", _moved(request)
    elif board := _BOARD_WRITE.match(path):
        gate = board[1]
    else:
        return
    if gate == "task":
        task = request.path_params.get("id", "")
        last = re.split("[/:]", path)[-1]
        gate = {"tasks": "create", "start": "start", "restart": "restart"}.get(last, "edit")
    line = {
        "event": "board_refusal",
        "gate": gate,
        "key": (isinstance(refused, SkillRefusal) and refused.rule) or refused.code,
        "task": task,
    }
    sys.stderr.write(json.dumps(line) + "\n")


def _moved(request: Request) -> str:
    """The key a refused `:transition` names, empty for a body that is no such request."""
    try:
        sent = from_json(request.scope.get(_WHOLE) or b"{}")
    except ValueError:
        return ""
    key = sent.get("key") if isinstance(sent, dict) else None
    return key if isinstance(key, str) else ""


class _Body:
    """A request's body. One declared no longer than `_READ_AHEAD_BYTES` is read on the event loop before a worker
    takes the request, so the worker waits for no hop back to the loop; a longer one is read by the worker only as much
    as its route asks for, so a push over its limit is refused without the body being taken off the wire."""

    def __init__(self, request: Request) -> None:
        self._chunks = request.stream()
        self._held = bytearray()
        self._left = False

    async def fill(self, size: int) -> None:
        try:
            while len(self._held) < size and (chunk := await anext(self._chunks, b"")):
                self._held += chunk
        except ClientDisconnect:
            self._left = True  # raised to the worker, whose write is then timed as any other

    async def drain(self) -> None:
        """Read past what is left of the body: the server says a client left only after the body's end."""
        with suppress(ClientDisconnect):  # which the request then remembers
            async for _ in self._chunks:
                pass

    def __call__(self, size: int) -> bytes:
        if size <= 0:
            return b""
        if size > len(self._held) and not self._left:
            from_thread.run(self.fill, size)
        if self._left:
            raise ClientDisconnect
        taken = bytes(self._held[:size])
        del self._held[:size]
        return taken


def writing(work: Callable[[Request], Response | None]) -> Callable[[Request], Awaitable[Response]]:
    """`work`, which blocks, as a Starlette endpoint that runs it on a worker thread; it answers None where a deployment
    leaves the route unconfigured. A write is answered once the snapshot read after it holds what it published; every
    write observes its steps' timings in `starpulse_write_duration_seconds`, and one that takes
    `write_steps.SLOW_WRITE_S` or more logs them."""

    @functools.wraps(work)
    async def endpoint(request: Request) -> Response:
        sent = request.scope[_BODY] = _Body(request)
        arrived = time.monotonic()
        declared = request.headers.get("Content-Length", "")
        if declared.isdigit() and int(declared) <= _READ_AHEAD_BYTES:
            await sent.fill(int(declared))

        def run() -> Response:
            key = keyed_writer(request)  # a bad key raises here: no step of a write has begun
            named = declared_writer(request) or ANONYMOUS  # an intake's producer is not the operator
            try:
                with write_steps.timed(request.url.path, arrived) as steps, writing_as(named, agent=key):
                    try:
                        response = work(request)
                    except ClientDisconnect:
                        return Response(status_code=400)  # the client left mid-body; nobody reads this
            finally:
                template = request.scope.get(ROUTE)
                label = operation_key(request.method, template) if template else "other"
                write_durations.observe(label, arrived, steps)
            if response is None:
                return PlainTextResponse("Not Found", 404)
            return response

        return await on_worker(request, run)

    return endpoint


def _cross_site(request: Request) -> Refusal | None:
    headers = request.headers
    return write_refusal(headers.get("Origin"), headers.get("Host"), headers.get("Content-Type"))


def body(request: Request, size: int) -> bytes:
    """The next `size` bytes of the request's body, read from a worker thread."""
    read = request.scope[_BODY](size)
    write_steps.step("body")
    return read


def whole(request: Request) -> bytes:
    """The request's whole body, the same bytes each time it is asked for."""
    client_commit.set(request.headers.get("X-StarPulse-Client-Commit", ""))
    if (read := request.scope.get(_WHOLE)) is None:
        read = request.scope[_WHOLE] = body(request, int(request.headers.get("Content-Length") or 0))
    return read


def request_key(request: Request) -> str | None:
    """The retry key the write was sent under: its `Idempotency-Key` header's, else the `requestId` of its query, else of
    its body; raises a 422 for a header's or a query's of a length no key has. A body's is judged by its route's model,
    which refuses the write before it is kept."""
    asked = query(request).get("requestId")
    for name, sent in (
        ("Idempotency-Key", request.headers.get("Idempotency-Key")),
        ("requestId", asked[-1] if asked else None),
    ):
        if sent is not None:
            if not 1 <= len(sent) <= REQUEST_ID_MAX:
                raise Unprocessable(error=f"{name} is 1 to {REQUEST_ID_MAX} characters").refused()
            return sent
    try:
        sent = from_json(whole(request) or b"{}")
    except ValueError:
        return None  # no JSON: the route's model refuses it
    key = sent.get("requestId") if isinstance(sent, dict) else None
    return key if isinstance(key, str) else None


def _once(
    work: Callable[[Request], Any],
    read: Callable[[Any], Any] | None = None,
    keeps: Callable[[Any], bool] | None = None,
) -> Callable[[Request], Any]:
    """`work`, then `read` of what it made, once per `requestId`. What `work` made is kept apart from the answer, so a
    `read` that fails is made again by the repeat without writing again. `keeps` is for a route with no `read`."""
    writes, answered = Replays(), Replays()

    def run(request: Request) -> Any:
        key = request_key(request)
        if read is None:
            return writes.run(key, lambda: work(request), keeps)
        return answered.run(key, lambda: read(writes.run(key, lambda: work(request), keeps)))

    return run


def etagged[M: BaseModel](
    model: type[M], record: object, *, include: set[str] | None = None, exclude: set[str] | None = None
) -> M:
    """`record` as `model`, its `etag` covering the fields `include` and `exclude` leave: those a caller can edit."""
    body = model.model_validate(record)
    editable = body.model_dump_json(include=include, exclude=exclude).encode()
    return body.model_copy(update={"etag": hashlib.sha256(editable).hexdigest()[:16]})


def model_body[M: BaseModel](request: Request, model: type[M]) -> M:
    """The request's whole body as `model`, strictly; raises its 422."""
    raw = whole(request)
    return signed(checked(model, lambda: model.model_validate_json(raw, strict=True)))


def returned(
    kind: str,
    work: Callable[[Request], Any],
    status: int = 200,
    *,
    read: Callable[[Any], object] | None = None,
    keeps: Callable[[Any], bool] | None = None,
    keyed: bool = True,
) -> Callable[[Request], Awaitable[Response]]:
    """`work`, which returns a `kind` model and raises its refusals, answered with `status`, on a worker; None where a
    deployment leaves the route unconfigured. `write_guard` has refused a write it must not answer before it runs.
    With `read`, `work` only writes and `read` makes the model of what it made. A `keyed` write applies once per
    `requestId`, unless `keeps` says what it made is a refusal; an intake route takes none."""
    once = _once(work, read, keeps) if keyed else work

    def handle(request: Request) -> Response | None:
        made = once(request)
        write_steps.step("work")
        return None if made is None else answer(request, encode(kind, made), status)

    return writing(handle)


def recorded(work: Callable[[Request], None]) -> Callable[[Request], Awaitable[Response]]:
    """`work`, which hands what it is sent on and returns nothing, answered 202 with no body, once per `requestId`."""
    once = _once(work)

    def handle(request: Request) -> Response:
        once(request)
        return Response(status_code=202)

    return writing(handle)


def returned_then(
    kind: str, work: Callable[[Request], tuple[object, Callable[[], None]]], *, keyed: bool = True
) -> Callable[[Request], Awaitable[Response]]:
    """`returned` for a `work` that also hands back what to call once the answer is sent, and only then: a client that
    closed before its answer, or an answer the server fails to send, leaves it uncalled. A repeat under the same
    `requestId` answers the same and calls it again."""
    once = _once(work) if keyed else work

    def handle(request: Request) -> Response:
        made, then = once(request)
        response = answer(request, encode(kind, made))
        response.background = BackgroundTask(then)
        return response

    answered = writing(handle)

    @functools.wraps(answered)
    async def endpoint(request: Request) -> Response:
        response = await answered(request)
        # asked before the send: the server drops a send to a closed connection without a word, and after any send every
        # request reads disconnected
        await request.scope[_BODY].drain()
        if await request.is_disconnected():
            response.background = None
        return response

    return endpoint


def encoded(
    work: Callable[[Request], Any],
    *,
    read: Callable[[Any], tuple[int, bytes]] | None = None,
    keyed: bool = True,
) -> Callable[[Request], Awaitable[Response]]:
    """`work`, which returns its status and a body already encoded, as a read's cards are, answered on a worker; `read`
    and `keyed` as on `returned`. A route whose command keys its own writes is not `keyed` here."""
    once = _once(work, read) if keyed else work

    def handle(request: Request) -> Response:
        status, body = once(request)
        write_steps.step("work")
        return answer(request, body, status)

    return writing(handle)


def pushed(request: Request, ingest: Pushed, limit: int) -> dict:
    """What `ingest` answers one token-guarded push, raising its refusal; a body over `limit` is refused unread and the
    connection closed, since the body it left cannot be skipped."""
    try:
        declared = int(request.headers.get("Content-Length") or 0)
    except ValueError:
        declared = 0
    if declared > limit:
        raise BodyTooLarge(limit=limit).refused(close=True)
    status, result = ingest(request.headers.get("Authorization"), body(request, max(declared, 0)))
    if status >= 400:
        raise InvalidBody.model_validate(result).refused() if "detail" in result else relayed(status, result["error"])
    return result


def keyed_writer(request: Request) -> str | None:
    """What the request's key names: None for a request with no key, else the session's `<harness>:<session>`. A key
    this server did not sign raises its 401."""
    sent = request.headers.get(agent_key.HEADER, "").strip()
    if not sent or sent.startswith("${env:"):  # Cursor sends an unset variable as written
        return None
    try:
        return agent_key.named_by(sent)
    except agent_key.Forged:
        raise BadAgentKey().refused() from None


def declared_writer(request: Request) -> str:
    """Who makes the request: its key's session, else the writer its header names, else the operator. "" for a request
    outside `/api` that names none."""
    if (key := keyed_writer(request)) is not None:
        return key
    if named := request.headers.get(HEADER, "").strip():
        return named
    return OPERATOR if request.url.path.startswith("/api/") else ""


async def key_guard(request: Request) -> None:
    """A dependency of every `/api` route: a bad key raises its `Refusal`."""
    keyed_writer(request)


async def write_guard(request: Request) -> None:
    """The one guard of every write route, a dependency of each: a write with a bad key, one another web page may have
    sent, or from an address outside `writers`, raises its `Refusal` before the handler reads a byte of the body."""
    keyed_writer(request)
    refused = _cross_site(request)
    if refused is None and not may_write(source := client(request)):
        refused = source_refusal("A write", source)
    if refused is not None:
        raise refused


async def refuse(request: Request, refusal: Refusal) -> Response:
    """The one handler of every refusal a write raises: its status, its model's body, and when the board cannot take
    the write now, the `Retry-After` that asks the client to send it again: never for a switch that may have been made,
    which the client reads before asking again. Its code goes on the request's span, and a refused board write is
    logged."""
    trace.get_current_span().set_attribute("starpulse.refusal", refusal.model.code)
    _count_refused(request, refusal.model)
    body = refusal_body(refusal.status, refusal.model)
    resend = refusal.status == 503 and not isinstance(refusal.model, SwitchUnconfirmed)
    response = answer(request, body, refusal.status, retry_after=RETRY_AFTER_S if resend else None, close=refusal.close)
    response.headers.update(refusal.headers)
    return response


async def refuse_unknown(request: Request, error: Exception) -> Response:
    """A write the writer may have made with no answer: a 503 with its own code and no `Retry-After`, so no client sends
    it again unasked."""
    response = await refuse(request, WriteOutcomeUnknown().refused())
    del response.headers["Retry-After"]
    return response


async def refuse_locked(request: Request, error: Exception) -> Response:
    """A request that gave up on the store's lock while `starpulse migrate` held it, answered as the refusal naming the
    migration; any other store error is raised on."""
    if not (named := getattr(error, "detail", None)):
        raise error
    return await refuse(request, StoreMigrating(holds=named[0]).refused())
