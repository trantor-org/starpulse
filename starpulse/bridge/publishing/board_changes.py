"""The Board's live changes on a JetStream stream: the Board writer publishes each card change it folds, and the API's
pages and subscriptions resume from a stream position.

The stream keeps the newest `KEEP` messages. A reader past them is refused (`attach` answers None) and its client reads the
tasks table again.
"""

import concurrent.futures
import contextlib
import json
import logging
import queue
import threading
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, TypeVar

from nats.errors import Error as NatsError
from nats.errors import MaxPayloadError
from nats.js.api import ConsumerConfig, DeliverPolicy, RetentionPolicy, StorageType, StreamConfig

from starpulse.bridge.publishing.publisher import Publisher, Unavailable
from starpulse.event_log.readmodel.changes import KEEP, Attached, Change

logger = logging.getLogger(__name__)

PREFIX = "changes."
SUBJECTS = f"{PREFIX}>"
_ANSWER_S = 5.0
_ATTACH_S = 10.0
#: What a stopping process gives the server for the stream position, so the read ends within 50 ms: a full stop sends the
#: server `SIGTERM` with the process, and it then takes calls it never answers.
_STOPPING_S = 0.03
T = TypeVar("T")


class BoardChanges:
    def __init__(self, url: str, board: str, keep: int = KEEP) -> None:
        self._name = f"starpulse-changes-{board}"
        config = StreamConfig(
            name=self._name,
            subjects=[SUBJECTS],
            retention=RetentionPolicy.LIMITS,
            storage=StorageType.FILE,
            max_msgs=keep,
        )
        self._link = Publisher(url, self._name, [SUBJECTS], config=config)
        #: Names each message `<writer>-<n>`: a batch sent again after a failure carries the ids of the ones that did land,
        #: and the stream drops those.
        self._writer, self._sent = uuid.uuid4().hex, 0
        #: The queue of each attachment open. A failed call drops the connection, and every subscription on it with it.
        self._open: list[queue.Queue] = []
        #: The connections a failed call has dropped, so an attachment that registers after one knows its own is gone.
        self._dropped = 0
        self._lock = threading.Lock()
        #: Holds `_STOPPING_S` once `stopping` was called.
        self._stopping: concurrent.futures.Future[float] = concurrent.futures.Future()
        #: The newest position seen, whether read, published or followed: None before the first.
        self._head: int | None = None
        #: Whether a subscription keeps `_head` current, so a read of it asks the server nothing.
        self._following = False

    def _run(self, operation: Callable[[Any], Awaitable[T]], *give_up: concurrent.futures.Future[float]) -> T:
        """`Publisher.run`, which tells every attachment open (a `None` on its queue) when a call failed: its page
        reattaches at its position, as nothing more reaches a subscription the dropped connection held."""
        try:
            return self._link.run(operation, *give_up)
        except Unavailable:
            with self._lock:
                lost, self._open = self._open, []
                self._dropped += 1
                self._following = False  # the subscription went with the connection
            for stream in lost:
                stream.put(None)
            raise

    def save(self, changes: Sequence[Change]) -> int:
        """Publish `changes` in order, and return the stream position of the newest. Raises `Unavailable` when the server
        did not take them all: the caller sends the same changes again. A change over the server's size limit is logged and
        left out, as it would never land."""
        batch = [
            (f"{self._writer}-{self._sent + n}", f"{PREFIX}{kind}", json.dumps(data).encode())
            for n, (kind, data) in enumerate(changes, 1)
        ]

        async def publish(js: Any) -> int:
            head = 0
            for msg_id, subject, body in batch:
                try:
                    head = (await js.publish(subject, body, headers={"Nats-Msg-Id": msg_id}, timeout=_ANSWER_S)).seq
                except MaxPayloadError:
                    logger.error(
                        "StarPulse: the Board change %s is over the server's size limit and is not published", subject
                    )
            return head

        head = self._run(publish)
        self._sent += len(batch)
        self._seen(head)
        return head

    def stopping(self) -> None:
        """The process is stopping: a stream position, one already being read too, now waits only `_STOPPING_S` for the
        server. Called once."""
        self._stopping.set_result(_STOPPING_S)

    def head(self) -> int:
        """The position of the newest change this process has seen, 0 while there is none: the first call, and the first
        after a lost connection, asks the server and starts following the stream, and the others answer from what it
        delivered. A position that lags the stream replays changes a reader holds, never misses one. A stopping process
        the server does not answer gets the position last seen: a reader from an older position misses no change."""
        if self._following and self._head is not None:
            return self._head
        try:
            self._run(self._follow, self._stopping)
        except Unavailable:
            if not self._stopping.done() or self._head is None:
                raise
        assert self._head is not None
        return self._head

    def _seen(self, seq: int) -> None:
        with self._lock:
            self._head = max(self._head or 0, seq)

    async def _state(self, js: Any) -> Any:
        """The stream's state. One that ends before a position already seen was deleted and declared again: its end
        replaces that position, and the next `head` follows it anew."""
        head_before_ask = self._head  # a position that arrives while asking may pass the answer
        state = (await js.stream_info(self._name)).state
        if head_before_ask is not None and state.last_seq < head_before_ask:
            with self._lock:
                self._head, self._following = state.last_seq, False
        return state

    async def _follow(self, js: Any) -> None:
        with self._lock:
            dropped = self._dropped
        last = (await self._state(js)).last_seq
        self._seen(last)

        async def receive(message: Any) -> None:
            self._seen(message.metadata.sequence.stream)

        config = ConsumerConfig(deliver_policy=DeliverPolicy.BY_START_SEQUENCE, opt_start_seq=last + 1)
        await js.subscribe(SUBJECTS, stream=self._name, cb=receive, ordered_consumer=True, config=config)
        with self._lock:
            self._following = self._dropped == dropped  # a connection that dropped meanwhile took the subscription

    def attach(self, after: int) -> Attached | None:
        """The changes after position `after`, and the queue of each one after those; None when the stream no longer holds
        the changes after `after`, or never reached it, and the caller reads the tasks table again."""
        missed: list[Change] = []
        live: queue.Queue = queue.Queue()
        caught, cursor, gapped = threading.Event(), after, threading.Event()
        with self._lock:
            dropped = self._dropped

        async def subscribe(js: Any) -> Any:
            state = await self._state(js)
            last = state.last_seq
            if after > last or after + 1 < state.first_seq:
                return None
            if after == last:
                caught.set()

            async def receive(message: Any) -> None:
                nonlocal cursor
                seq = message.metadata.sequence.stream
                if seq <= cursor:  # an ordered consumer that reset replays from the stream's first message
                    return
                if seq != cursor + 1:  # the stream no longer holds a change between: the page reads the table again
                    gapped.set()
                    live.put(None)
                    caught.set()
                    return
                cursor = seq
                change = (message.subject.removeprefix(PREFIX), json.loads(message.data))
                if seq <= last:
                    missed.append(change)
                else:
                    live.put(change)
                if seq >= last:
                    caught.set()

            config = ConsumerConfig(deliver_policy=DeliverPolicy.BY_START_SEQUENCE, opt_start_seq=after + 1)
            return await js.subscribe(SUBJECTS, stream=self._name, cb=receive, ordered_consumer=True, config=config)

        subscription = self._run(subscribe)
        if subscription is None:
            return None

        def close() -> None:
            with self._lock:
                if live in self._open:
                    self._open.remove(live)
            # Not `_run`: the subscription may sit on a connection already dropped, and that failure must not drop this one.
            with contextlib.suppress(NatsError, OSError, TimeoutError):
                self._link.spawn(subscription.unsubscribe()).result(_ANSWER_S)

        with self._lock:
            kept = self._dropped == dropped
            if kept:
                self._open.append(live)
        if not kept:  # a connection dropped meanwhile: none would end this subscription, which may sit on the new one
            close()
            raise Unavailable("the connection dropped while the changes attached")

        if not caught.wait(_ATTACH_S):
            close()
            raise Unavailable(f"the changes after {after} did not arrive within {_ATTACH_S} s")
        if gapped.is_set():
            close()
            return None
        return missed, live, close
