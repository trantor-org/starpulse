"""The event streams as Starlette endpoints over frame generators. `/graphql` routes them."""

import contextlib
import functools
import itertools
import logging
import queue
import time
from collections.abc import Callable, Generator, Iterable, Iterator
from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import Response, StreamingResponse

from starpulse.contracts.api.dto.errors import Gone, Refusal
from starpulse.contracts.api.dto.errors import Unavailable as Busy
from starpulse.event_log.stream import Unavailable
from starpulse.views.adapters.inbound.api.answering import PLACE, answer, on_worker, refusal_body
from starpulse.views.adapters.inbound.api.table import Endpoint, Stream
from starpulse.views.application.queries.jobs_read import read_jobs

if TYPE_CHECKING:  # annotation only: `snapshots` and the feed are built by the caller
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.views.adapters.inbound.snapshots import Snapshots

logger = logging.getLogger(__name__)


#: Seconds a stream refused for a full stream pool is asked to wait before it reconnects.
_STREAM_RETRY_S = 5
#: Reads of the snapshot a stream tries to attach to before it refuses (a 503) instead of spinning a thread.
_ATTACH_READS = 8


class Unattachable(Exception):
    """No Board changes could be attached to: the caller answers 503 and the page retries."""


def _attach(attempt: Callable[[], Any]) -> Any:
    """`attempt`'s result once it attaches (not None), within `_ATTACH_READS` tries; `Unattachable` after that."""
    for _ in range(_ATTACH_READS):
        if (attached := attempt()) is not None:
            return attached
    raise Unattachable


#: A comment frame, sent while a stream is idle: a closed page fails the write of it, which ends the stream.
_PING = b": ping\n\n"


#: Seconds an idle event stream waits before a keep-alive comment, which is how a closed page is noticed.
_PING_S = 15.0


#: The headers of a stream's response, which a HEAD request is answered with alone.
EVENT_HEADERS = {"content-type": "text/event-stream", "cache-control": "no-store"}


def or_events(read: Endpoint, events: Callable[[Request], Response]) -> Endpoint:
    """`read`, except that a GET whose `Accept` names `text/event-stream` is answered by the stream `events` opens."""

    @functools.wraps(read)
    async def endpoint(request: Request) -> Response:
        if request.method == "GET" and "text/event-stream" in request.headers.get("accept", ""):
            return await on_worker(request, lambda: events(request))
        return await read(request)

    return endpoint


def _busy(request: Request, message: str) -> Response:
    """The 503 for a stream this server cannot open now."""
    body = refusal_body(request.url.path, 503, Busy(error=message))
    return answer(request, body, 503, retry_after=_STREAM_RETRY_S)


class Events(StreamingResponse):
    """An open stream's response: the frames the page reads, until it leaves or the server ends the stream."""

    def __init__(self, request: Request, stream: Stream) -> None:
        super().__init__(request.app.state.pump(stream.frames), headers=EVENT_HEADERS)
        self._stream = stream

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with contextlib.suppress(ValueError):  # a frame still being made on an abandoned thread: its generator is
                self._stream.frames.close()  # closed once that frame is dropped
            self._stream.release()


def scheduler_change(status: dict) -> dict:
    """The scheduler's `status` as the GraphQL `SchedulerChange` holds it: `sessionsByHarness` a list, not a map."""
    by_harness = [{"harness": harness, **sessions} for harness, sessions in status.get("sessionsByHarness", {}).items()]
    return {**status, "sessionsByHarness": by_harness or None}


def _frame(name: str, data: str) -> bytes:
    return f"event: {name}\ndata: {data}\n\n".encode()


class _HealthFrames:
    """The health frames of one stream. The components are read on connect, at least every `_PING_S` however busy the
    stream is, and on each delta while one is not ready or once the server announced it restarts: a ready server's deltas
    cost it no read in between."""

    def __init__(
        self, read: Callable[[bool], dict[str, Any]], render: Callable[[dict], str], clock: Callable[[], float]
    ) -> None:
        self._read, self._render, self._clock = read, render, clock
        self._state: dict[str, Any] = {}
        self._restarting = False
        #: When the components are read again, on `time.monotonic`.
        self.due = float("-inf")

    def __call__(self, change: tuple[str, dict] | None = None) -> Iterator[bytes]:
        """The health, when this delta or the time calls for a read that answers otherwise than the last."""
        self._restarting = self._restarting or (change is not None and change[0] == "restarting")
        unready = change is not None and not all(part["ready"] for part in self._state["components"])
        if not (unready or (change is not None and self._restarting)) and time.monotonic() < self.due:
            return
        self.due = time.monotonic() + _PING_S
        if (state := self._read(self._restarting)) != self._state:
            self._state = state
            yield _frame("next", self._render({**state, "at": self._clock()}))


def _numbered(
    position: int, render: Callable[[int, str, dict], bytes | None]
) -> Callable[[str, dict], Iterator[bytes]]:
    """The frames of one stream that follows from `position`: a `next` event of `render`'s JSON for each change it
    answers, told the change's own stream position."""
    at = position

    def frames(name: str, data: dict) -> Iterator[bytes]:
        nonlocal at
        if name == "restarting":  # the process's own notice: it holds no stream position
            return
        at += 1
        if (body := render(at, name, data)) is not None:
            yield b"event: next\ndata: %s\n\n" % body

    return frames


class Streams:
    """The streams the page holds open: the task, job and scheduler changes, and the server's health. Each
    handler answers a `Request` with the `Events` to write, raises the `Refusal` of one it cannot open, or answers a
    503 while none is free; it takes its place among the streams open from the request's `Place`."""

    def __init__(
        self,
        feed: BoardFeed,
        snapshots: Snapshots,
        build: Callable[[], str | None] = lambda: None,
        ready: Callable[[], dict[str, Any]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._feed = feed
        self._snapshots = snapshots
        self._build = build
        self._ready = ready
        self._clock = clock

    def task_changes(self, request: Request, position: int, render: Callable[[dict], str]) -> Response:
        """The task changes after stream `position`, each as a `next` event of `render`'s text; a 410 `Refusal` whose
        code is `REREAD` when the stream no longer holds the changes after `position`."""
        return self._changes(
            request, position, "the task list", lambda name, data: self._task_change(render, name, data)
        )

    def summary_changes(
        self, request: Request, position: int, render: Callable[[int, str, dict], bytes | None]
    ) -> Response:
        """`task_changes` with a `next` event of `render`'s JSON for each change it answers, told the change's own stream
        position."""
        return self._changes(request, position, "the task list", _numbered(position, render))

    def combined(
        self,
        request: Request,
        position: int,
        health: Callable[[dict], str],
        task: Callable[[int, str, dict], bytes | None],
        session: Callable[[dict], str],
        sessions: Callable[[], list[dict]] | None,
    ) -> Response:
        """`health`, `summary_changes` and `session_changes` on one stream, which a page holds open in place of three:
        each `next` event holds a `health`, a `task` or, unless `sessions` is None, a `session`. A 410 `Refusal` as
        `task_changes` raises."""

        def tagged(at: int, name: str, data: dict) -> bytes | None:
            body = task(at, name, data)
            return None if body is None else b'{"task":%s}' % body

        numbered = _numbered(position, tagged)

        def frames(name: str, data: dict) -> Iterator[bytes]:
            # `held` is a session as it stands, which is no change of the stream and so takes no position
            if name in ("session", "held") and sessions is not None:
                yield _frame("next", f'{{"session":{session(data)}}}')
            if name != "held":
                yield from numbered(name, data)

        def open_stream() -> Stream:
            missed, changes = self._since(position, "the task list")

            def replayed() -> Iterator[tuple[str, dict]]:
                yield from missed
                yield from (("held", row) for row in (sessions() if sessions else ()))

            reported = self._health_of(lambda state: f'{{"health":{health(state)}}}')
            return Stream(
                self._deltas(replayed(), changes, frames, reported), lambda: self._snapshots.unsubscribe(changes)
            )

        return self._admitted(request, open_stream)

    def job_changes(self, request: Request, position: int, render: Callable[[dict], str]) -> Response:
        """`task_changes` for the jobs: a `next` event of `render`'s text for each change of the workflows."""
        return self._changes(request, position, "the jobs", lambda name, data: self._job_change(render, name, data))

    def health(self, request: Request, render: Callable[[dict], str]) -> Response:
        """The server's health as a `next` event of `render`'s text when it connects, then another each time the components,
        the build or the restart change. The stream attaches at the log's head, so an announcement made after the connect
        reaches it before the worker exits."""

        def open_stream() -> Stream:
            _, changes = _attach(lambda: self._snapshots.watch_from(self._snapshots.position()))
            frames = self._deltas(None, changes, lambda _name, _data: iter(()), self._health_of(render))
            return Stream(frames, lambda: self._snapshots.unsubscribe(changes))

        return self._admitted(request, open_stream)

    def _health_of(self, render: Callable[[dict], str]) -> _HealthFrames:
        return _HealthFrames(self._health, render, self._clock)

    def _health(self, restarting: bool) -> dict[str, Any]:
        report = self._ready() if self._ready else {"components": {}}
        return {
            "components": [{"name": name, **component} for name, component in report["components"].items()],
            "build": self._build(),
            "restarting": restarting,
        }

    def scheduler_changes(self, request: Request, position: int, render: Callable[[dict], str]) -> Response:
        """`task_changes` for the scheduler: a `next` event of `render`'s text for each status it publishes."""
        return self._changes(
            request, position, "the scheduler", lambda name, data: self._scheduler_change(render, name, data)
        )

    def session_changes(
        self, request: Request, current: Callable[[], list[dict]], render: Callable[[dict], str | None]
    ) -> Response:
        """A `next` event of `render`'s text for each session `current` answers, then for each `session` change. It
        attaches before `current` reads, so no change between the two is lost."""

        def frames(name: str, data: dict) -> Iterator[bytes]:
            if name == "session" and (body := render(data)) is not None:
                yield _frame("next", body)

        def open_stream() -> Stream:
            missed, changes = _attach(lambda: self._snapshots.watch_from(self._snapshots.position()))

            def held() -> Iterator[tuple[str, dict]]:
                yield from (("session", row) for row in current())
                yield from missed

            return Stream(self._deltas(held(), changes, frames), lambda: self._snapshots.unsubscribe(changes))

        return self._admitted(request, open_stream)

    def _changes(
        self, request: Request, position: int, what: str, frames: Callable[[str, dict], Iterator[bytes]]
    ) -> Response:
        def open_stream() -> Stream:
            missed, changes = self._since(position, what)
            return Stream(self._deltas(missed, changes, frames), lambda: self._snapshots.unsubscribe(changes))

        return self._admitted(request, open_stream)

    def _since(self, position: int, what: str) -> tuple[list, queue.Queue]:
        if (attached := self._snapshots.watch_from(position)) is None:
            message = f"stream position {position} is no longer held: read {what} again"
            raise Refusal(410, Gone(error=message, code="REREAD"))
        return attached

    def _admitted(self, request: Request, open_stream: Callable[[], Stream]) -> Response:
        if not request.scope[PLACE].take():
            return _busy(request, "too many open streams; retry shortly")
        try:
            stream = open_stream()
        except Unattachable, Unavailable:
            request.scope[PLACE].give()
            return _busy(request, "the Board is still settling; retry shortly")
        return Events(request, stream)

    def _deltas(
        self,
        missed: Iterable | None,
        changes: queue.Queue,
        frames: Callable[[str, dict], Iterator[bytes]],
        health: _HealthFrames | None = None,
    ) -> Generator[bytes]:
        """The health on connect where the stream carries it, the frames of each delta in `missed`, a ping that marks them
        replayed (neither for None, a stream that replays nothing), then those of each that arrives on `changes`, pinging once `_PING_S` pass with no byte sent, however
        many changes this stream draws nothing for; ends when the changes connection was lost."""
        if health:
            yield from health()
        if missed is not None:
            for change in missed:
                yield from frames(*change)
            yield _PING
        due = time.monotonic() + _PING_S
        while True:
            if health and time.monotonic() >= health.due:
                for frame in health():
                    yield frame
                    due = time.monotonic() + _PING_S
            if time.monotonic() >= due:
                yield _PING
                due = time.monotonic() + _PING_S
            wake = min(due, health.due) if health else due
            try:
                change = changes.get(timeout=max(0.0, wake - time.monotonic()))
            except queue.Empty:
                continue
            if change is None:  # the changes connection was lost: the page reconnects at its position
                changes.task_done()
                return
            try:
                for frame in itertools.chain(frames(*change), health(change) if health else ()):
                    yield frame
                    due = time.monotonic() + _PING_S
            finally:
                changes.task_done()  # `Snapshots.announce` waits for the marks of what it queued

    def _task_change(self, render: Callable[[dict], str], name: str, data: dict) -> Iterator[bytes]:
        if name == "task":
            settled = data.get("settled")
            change = {"id": data["id"], "machine": "board", "task": self._feed.task(data["id"])}
            yield _frame("next", render({**change, "settled": settled and {"id": data["id"], **settled}}))
        elif name == "move":
            machine_task = {**data["agent"], "machine": data["machine"]}  # the move's instance names no machine itself
            yield _frame("next", render({"id": data["id"], "machine": data["machine"], "machineTask": machine_task}))

    def _job_change(self, render: Callable[[dict], str], name: str, data: dict) -> Iterator[bytes]:
        if name == "error":
            held = read_jobs(self._feed)
            yield _frame(
                "next",
                render(
                    {
                        "jobs": held["dags"],
                        "error": data["error"],
                        "pools": held["pools"],
                        "domains": held["domains"],
                        "cues": held["cues"],
                    }
                ),
            )

    def _scheduler_change(self, render: Callable[[dict], str], name: str, data: dict) -> Iterator[bytes]:
        if name == "scheduler":
            yield _frame("next", render(scheduler_change(data)))
