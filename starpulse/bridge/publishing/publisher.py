"""A synchronous JetStream client over `nats-py`, whose connection lives on a loop thread of its own.

Nothing connects until the first call, so the bridge starts before the server is up; each connection declares the
stream and its consumers once, as it opens, and again when a call finds the stream deleted. A call that cannot reach the
server raises `Unavailable` and the next one reconnects and declares the stream again. It publishes, and `run` hands any
other JetStream operation (the consumers) the same connection.
"""

import asyncio
import collections
import concurrent.futures
import contextlib
import logging
import math
import threading
import time
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from typing import Any, TypeVar

import nats
from nats.errors import ConnectionClosedError, MaxPayloadError, StaleConnectionError
from nats.errors import Error as NatsError
from nats.js.api import ConsumerConfig, PubAck, RetentionPolicy, StorageType, StreamConfig
from nats.js.errors import BadRequestError, NoStreamResponseError, NotFoundError

from starpulse.event_log.outbox.stream import Unavailable

__all__ = ["Publisher", "Unavailable", "unanswered", "wait_budget"]

#: Messages kept per subject: the newest events of a task or pull request, which is what a late subscriber starts from.
PER_SUBJECT = 100
#: How long the stream keeps a message: a subject whose newest event is older replays nothing to a late subscriber.
TOPIC_MAX_AGE_S = 90 * 24 * 3600.0
_TIMEOUT_S = 5.0
T = TypeVar("T")
logger = logging.getLogger(__name__)
#: This thread's own, so no task or callback inherits it: `left`, the seconds its `wait_budget` has not yet waited, and
#: `unanswered`, its count of calls that raised `Unavailable`.
_waits = threading.local()


@contextlib.contextmanager
def wait_budget(seconds: float) -> Generator[None]:
    """Every `Publisher.run` this thread makes inside the block, a bucket's reads too, draws on one budget of `seconds`
    of waiting for the server: a call waits no longer than what is left, spends what it waited and raises `Unavailable`
    once that is gone, and one made after it reaches no server. Time between calls spends nothing."""
    _waits.left = seconds
    try:
        yield
    finally:
        del _waits.left


def unanswered() -> int:
    """How many `Publisher.run` calls of this thread have raised `Unavailable`: one read before and after a piece of work
    tells of a call whose failure the work swallowed."""
    return getattr(_waits, "unanswered", 0)


async def log_nats_error(exc: Exception) -> None:
    """`nats-py`'s `error_cb`: a lost or refused connection (every reload restarts the server) is one WARNING line.

    The client reconnects on its own; any other error, such as a handler's exception, keeps the default's ERROR traceback.
    """
    if isinstance(exc, StaleConnectionError | ConnectionClosedError | OSError):
        logger.warning("nats: %s: %s", type(exc).__name__, exc)
    else:
        logger.error("nats: encountered error", exc_info=exc)


def _calling(callback: Callable[[], None]) -> Callable[[Any], Awaitable[None]]:
    async def receive(_message: Any) -> None:
        callback()

    return receive


async def delete_consumers(js, stream: str, names: Sequence[str]) -> None:
    """Delete each of `stream`'s consumers `names`; one already gone is passed over."""
    for name in names:
        with contextlib.suppress(NotFoundError):
            await js.delete_consumer(stream, name)


class Publisher:
    def __init__(
        self,
        url: str,
        stream: str,
        subjects: list[str],
        *,
        work_queue: bool = False,
        config: StreamConfig | None = None,
        consumers: Sequence[ConsumerConfig] = (),
        retired: Sequence[str] = (),
    ) -> None:
        """A `work_queue` stream keeps each message until a consumer acknowledges it, instead of the newest `PER_SUBJECT`
        for up to `TOPIC_MAX_AGE_S`.

        A `config` (`bridge.following.durable.stream_config`) replaces both, and its `consumers` are created each time the stream is
        declared, so they exist before the first publish, and the `retired` ones are deleted.
        """
        self._url = url
        kept = (
            {"retention": RetentionPolicy.WORK_QUEUE}
            if work_queue
            else {"max_msgs_per_subject": PER_SUBJECT, "max_age": TOPIC_MAX_AGE_S}
        )
        self._config = config or StreamConfig(name=stream, subjects=subjects, storage=StorageType.FILE, **kept)
        self._consumers, self._retired = consumers, retired
        self._loop = asyncio.new_event_loop()
        self._client: Any = None
        self._js: Any = None
        self._one = asyncio.Lock()
        self._listening: list[tuple[str, Callable[[], None]]] = []
        self._subscribed = 0  # how many of `_listening` the open connection has subscribed
        #: What a pull request waits on: set when the connection was lost or replaced, since the server forgot its requests.
        self._renewals: set[asyncio.Event] = set()
        #: The messages readers have acknowledged and the loop has not yet sent: one wake of the loop sends them all.
        self._acks: collections.deque[Any] = collections.deque()
        self._acking = threading.Lock()
        self._sending: set[asyncio.Task[None]] = (
            set()
        )  # held until done: a task nothing refers to may be collected mid-run
        self._thread = threading.Thread(target=self._loop.run_forever, name="bridge-nats", daemon=True)
        self._thread.start()

    def publish(self, subject: str, body: bytes, msg_id: str, headers: Mapping[str, str] | None = None) -> PubAck:
        """Publish `body` and return the stream's ack; `msg_id` makes a republish within the duplicate window a no-op,
        acked as a `duplicate`."""
        return self.run(
            lambda js: js.publish(subject, body, headers={**(headers or {}), "Nats-Msg-Id": msg_id}, timeout=_TIMEOUT_S)
        )

    def listen(self, subject: str, callback: Callable[[], None]) -> None:
        """Call `callback` for each message on the core `subject` once connected; set before the first call to `run`."""
        self._listening.append((subject, callback))

    async def attach(self, _js: Any = None) -> None:
        """Subscribe each `listen` the open connection has not subscribed yet; `run` it to connect first."""
        for subject, callback in self._listening[self._subscribed :]:
            await self._client.subscribe(subject, cb=_calling(callback))
            await self._client.flush(
                timeout=_TIMEOUT_S
            )  # a signal sent once this returns reaches the listener: the server has the subscription
            self._subscribed += 1

    def signal(self, subject: str, *, wait: bool = True, within_s: float | None = None) -> None:
        """Publish an empty core message on `subject` (outside any stream) to whoever listens.

        Without `wait` it is sent from the loop and a failure is logged, not raised: for a caller that must not stall on
        the server. One that waits but has only so long passes `within_s`."""

        async def send(_js: Any) -> None:
            await self._client.publish(subject)
            await self._client.flush(timeout=_TIMEOUT_S)

        if wait:
            give_up: concurrent.futures.Future[float] | None = None
            if within_s is not None:
                give_up = concurrent.futures.Future()
                give_up.set_result(within_s)
            self.run(send, give_up)
            return

        def failed(sent: concurrent.futures.Future[None]) -> None:
            if not sent.cancelled() and (exc := sent.exception()):
                logger.warning("signal %s not sent: %s: %s", subject, type(exc).__name__, exc)

        self.spawn(self.within(send)).add_done_callback(failed)

    def run(
        self, operation: Callable[[Any], Awaitable[T]], give_up: concurrent.futures.Future[float] | None = None
    ) -> T:
        """Run `operation(jetstream)` on the loop thread once the stream exists, and return what it returns.

        Once `give_up` holds a number of seconds, a call, one already waiting too, has only those left.

        A `MaxPayloadError` is permanent, not an outage: it reaches the caller as it is, and the connection stays.
        """
        left = min(getattr(_waits, "left", math.inf), _TIMEOUT_S * 3)
        if left <= 0:  # no request, so a healthy connection is not dropped for a call nothing waits on
            _waits.unanswered = unanswered() + 1
            raise Unavailable("TimeoutError: the caller's wait budget is spent")
        started = time.monotonic()
        future = asyncio.run_coroutine_threadsafe(self._run(operation), self._loop)
        waited = [future] if give_up is None else [future, give_up]
        try:
            concurrent.futures.wait(waited, left, concurrent.futures.FIRST_COMPLETED)
            return future.result(timeout=give_up.result() if give_up is not None and give_up.done() else 0)
        except MaxPayloadError:
            raise
        except (NatsError, OSError, TimeoutError) as exc:
            future.cancel()
            _waits.unanswered = unanswered() + 1
            raise Unavailable(f"{type(exc).__name__}: {exc}") from exc
        finally:
            if hasattr(_waits, "left"):
                _waits.left -= time.monotonic() - started

    def spawn(self, work: Awaitable[T]) -> concurrent.futures.Future[T]:
        """Run `work` on the loop beside the operations `run` serializes; the caller cancels it or ignores its result."""
        return asyncio.run_coroutine_threadsafe(work, self._loop)

    async def within(self, operation: Callable[[Any], Awaitable[T]]) -> T:
        """`run` for work already on the loop: the same connection and declaration, awaited instead of waited for."""
        return await self._run(operation)

    async def _run(self, operation: Callable[[Any], Awaitable[T]]) -> T:
        async with self._one:  # the tail and the bridge's requests share the connection: one connects, one drops it
            try:
                if self._js is None:
                    self._client = await nats.connect(
                        self._url,
                        connect_timeout=_TIMEOUT_S,
                        max_reconnect_attempts=-1,
                        error_cb=log_nats_error,
                        reconnected_cb=self._renewed,
                    )
                    self._js = self._client.jetstream()
                    await self.attach()
                    # once per connection: declaring costs a JetStream API call per consumer, too dear before every publish
                    await self._declare()
                try:
                    return await operation(self._js)
                except NoStreamResponseError:  # the stream was deleted under this connection: declare it again
                    await self._declare()
                    return await operation(self._js)
            except MaxPayloadError:
                raise
            except BaseException:
                await self._drop()
                raise

    async def client(self) -> Any:
        """The connected core client, for work that subscribes to a subject of its own."""
        return await self._run(self._current)

    async def _current(self, _js: Any) -> Any:
        return self._client

    def renewals(self) -> asyncio.Event:
        """An event set each time the connection was lost or replaced; a call on the loop. `unrenewed` ends it."""
        event = asyncio.Event()
        self._renewals.add(event)
        return event

    def unrenewed(self, event: asyncio.Event) -> None:
        self._renewals.discard(event)

    async def _renewed(self) -> None:
        for event in self._renewals:
            event.set()

    def acknowledger(self, message: Any) -> Callable[[], None]:
        """A call, from any thread, that acknowledges `message`: the acks made before the loop next runs go out together,
        as one write to the server. One that finds the connection gone is not sent, and the stream delivers it again."""

        def acknowledge() -> None:
            self._acks.append(message)
            if self._acking.acquire(blocking=False):
                self._loop.call_soon_threadsafe(self._send_acks)

        return acknowledge

    def _send_acks(self) -> None:
        self._acking.release()
        sending = self._loop.create_task(self._ack_all())
        self._sending.add(sending)
        sending.add_done_callback(self._sending.discard)

    async def _ack_all(self) -> None:
        while self._acks:
            with contextlib.suppress(NatsError, OSError):
                await self._acks.popleft().ack()

    async def _declare(self) -> None:
        """Create the stream, which also recreates a deleted store; a stream an older release made for other subjects is updated."""
        try:
            await self._js.add_stream(self._config)
        except BadRequestError:
            await self._js.update_stream(self._config)
        for consumer in self._consumers:
            await self._js.add_consumer(self._config.name, config=consumer)
        await delete_consumers(self._js, str(self._config.name), self._retired)

    async def _drop(self) -> None:
        client, self._client, self._js, self._subscribed = self._client, None, None, 0
        await self._renewed()
        if client is not None:
            try:
                await client.close()
            except NatsError, OSError:
                pass

    async def _end(self) -> None:
        try:
            await self._drop()
        finally:
            await self._loop.shutdown_default_executor()  # the threads `run_in_executor` and `to_thread` started

    def close(self) -> None:
        """Drop the connection and end the loop thread, which ends too when the drop fails or outlasts its wait.

        Returns once the thread and those it ran work on have ended; closing again does nothing."""
        if not self._thread.is_alive():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._end(), self._loop).result(timeout=_TIMEOUT_S)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=_TIMEOUT_S)
