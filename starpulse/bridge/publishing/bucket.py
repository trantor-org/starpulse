"""A JetStream key-value bucket over `nats-py`: the `Bucket` port the pulls and runs workers keep their state through.

Puts and reads share the `Publisher` connection, so a call that cannot reach the server raises `Unavailable` and the next
one reconnects and declares the bucket again. A watch holds a connection of its own, so a put that drops the shared one
never silences it; it starts again, after a delay, when its connection or bucket is lost.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import nats
from nats.errors import Error as NatsError
from nats.errors import MaxPayloadError
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy, KeyValueConfig, StorageType
from nats.js.errors import BadRequestError, KeyWrongLastSequenceError, NoStreamResponseError, NotFoundError

from starpulse.bridge.publishing.publisher import Publisher, log_nats_error
from starpulse.event_log.bucket import Changes, Stop

logger = logging.getLogger(__name__)
_RETRY_S = 5.0
_TIMEOUT_S = 5.0
_GONE = ("DEL", "PURGE")
_WRONG_LAST = (10071, 10164)  # the server's codes for a write whose last revision is not the key's


def _live(held: dict[str, bytes], messages: dict[str, Any]) -> dict[str, bytes]:
    """`held` after each key's newest message: its value, or gone for a delete."""
    found = dict(held)
    for key, message in messages.items():
        if (message.headers or {}).get("KV-Operation") in _GONE:
            found.pop(key, None)
        else:
            found[key] = message.data
    return found


class JetStreamBucket(Publisher):
    def __init__(self, url: str, bucket: str, *, ttl: float | None = None) -> None:
        """`ttl` seconds after which a key not put again expires; none keeps each key until it is deleted."""
        super().__init__(url, bucket, [])
        self._url = url
        self._kv_config = KeyValueConfig(bucket=bucket, history=1, ttl=ttl, storage=StorageType.FILE)
        self._kv: Any = None
        self._calls = 0  # the calls using the connection now; a call on the loop
        self._failed: Any = None  # the connection a call failed on, dropped once no call uses it
        # Each filter `entries` read: when the bucket was made, its last write then, and the live entries.
        self._read: dict[str, tuple[datetime | None, int, dict[str, bytes]]] = {}

    async def _run[T](self, operation: Callable[[Any], Awaitable[T]]) -> T:
        # Bucket calls are independent (a `swap` compares revisions), so only connecting and declaring take the lock of
        # `Publisher._run`: the calls use the connection at once, and none waits out another's round trips.
        await super()._run(self._current)
        js = self._js
        self._calls += 1
        try:
            try:
                return await operation(js)
            except NoStreamResponseError:  # the stream was deleted under this connection: declare it again
                await self._declare()
                return await operation(js)
        except MaxPayloadError:
            raise
        except BaseException:
            self._failed = js
            raise
        finally:
            self._calls -= 1
            if not self._calls and self._js is self._failed:  # sooner, a drop would fail the calls still on it
                await self._drop()

    async def _declare(self) -> None:
        self._kv = await self._js.create_key_value(config=self._kv_config)

    def put(self, key: str, value: bytes) -> None:
        self.run(lambda _js: self._kv.put(key, value))

    def get(self, key: str) -> bytes | None:
        async def read(_js: Any) -> bytes | None:
            try:
                return (await self._kv.get(key)).value
            except NotFoundError:  # never put, deleted or expired
                return None

        return self.run(read)

    def delete(self, key: str) -> None:
        self.run(lambda _js: self._kv.delete(key))

    def swap(self, key: str, change: Callable[[bytes | None], bytes | None]) -> None:
        async def write(_js: Any) -> None:
            while True:
                try:
                    entry = await self._kv.get(key)
                    held, revision = entry.value, entry.revision
                except NotFoundError:  # never put, deleted or expired
                    held, revision = None, None
                value = change(held)
                try:
                    if value is None:
                        if held is not None:
                            await self._kv.delete(key, last=revision)
                    elif revision is None:
                        await self._kv.create(key, value)
                    else:
                        await self._kv.update(key, value, last=revision)
                    return
                except KeyWrongLastSequenceError:  # another write came between: change that one
                    continue
                except BadRequestError as exc:  # the same, from `delete`, which `nats-py` leaves unnamed
                    if exc.err_code not in _WRONG_LAST:
                        raise

        self.run(write)

    def entries(self, keys: str = ">", since: float | None = None) -> dict[str, bytes]:
        """A deleted key keeps its delete marker as its last message, so reading each key's last message costs more for
        every key ever deleted. In a bucket whose keys do not expire (an expiry writes nothing), a read without `since`
        therefore keeps what it found, and the next one takes only the writes after it. A marker purge would have to
        drop what is kept. With `since`, only the keys last written then or later are read."""
        stream = f"KV_{self._kv_config.bucket}"

        async def read(js: Any) -> dict[str, bytes]:
            if since is not None:
                start = datetime.fromtimestamp(since, UTC)
                policy = ConsumerConfig(deliver_policy=DeliverPolicy.BY_START_TIME, opt_start_time=start)
                return _live({}, await self._delivered(js, keys, policy))
            if self._kv_config.ttl is not None:
                policy = ConsumerConfig(deliver_policy=DeliverPolicy.LAST_PER_SUBJECT)
                return _live({}, await self._delivered(js, keys, policy))
            info = await js.stream_info(stream)  # before the consumer: no write up to this one is missed
            made, written = info.created, info.state.last_seq
            held_made, held_written, held = self._read.get(keys, (None, 0, {}))
            if held_made != made:  # nothing kept yet, or of a bucket since deleted and made again
                held_written, held = 0, {}
            if written > held_written:
                policy = ConsumerConfig(deliver_policy=DeliverPolicy.BY_START_SEQUENCE, opt_start_seq=held_written + 1)
                held = _live(held, await self._delivered(js, keys, policy))
            self._read[keys] = made, written, held
            return dict(held)

        return self.run(read)

    async def _delivered(self, js: Any, keys: str, config: ConsumerConfig) -> dict[str, Any]:
        """The newest message of each key that a consumer of `config` holds, the consumer deleted at once: never a watch
        or a get per key, since a watch leaves its consumer for the server to count against its limit for minutes, and a
        get per key loads the server and this loop. The server pushes the messages: a pull's `fetch` starts a task for
        each, which beside busy threads took seconds for 1,500 keys."""
        stream, prefix = f"KV_{self._kv_config.bucket}", f"$KV.{self._kv_config.bucket}."
        messages: list[Any] = []
        last = asyncio.Event()

        async def take(message: Any) -> None:
            messages.append(message)
            if not message.metadata.num_pending:
                last.set()

        subscription = await self._client.subscribe(self._client.new_inbox(), cb=take)
        try:
            config.deliver_subject, config.filter_subject = subscription.subject, prefix + keys
            config.ack_policy, config.inactive_threshold = AckPolicy.NONE, _TIMEOUT_S
            consumer = await js.add_consumer(stream, config)
            try:
                if consumer.num_pending or consumer.delivered.consumer_seq:  # else no message will come
                    try:
                        await asyncio.wait_for(last.wait(), _TIMEOUT_S)
                    except TimeoutError:
                        # A key removed before its delivery leaves no message to say it is the last: the read is
                        # whole only if the server has none left to send and each one it sent arrived.
                        info = await js.consumer_info(stream, consumer.name)
                        if info.num_pending or len(messages) < info.delivered.consumer_seq:
                            raise
            finally:
                await js.delete_consumer(stream, consumer.name)
        finally:
            await subscription.unsubscribe()
        # a write during the read follows the older one
        return {message.subject.removeprefix(prefix): message for message in messages}

    def position(self) -> int:
        async def read(js: Any) -> int:
            return (await js.stream_info(f"KV_{self._kv_config.bucket}")).state.last_seq

        return self.run(read)

    def watch(
        self,
        handle: Callable[[Changes], None],
        stop: Stop,
        keys: str = ">",
        after: int | None = None,
        held: Collection[str] = (),
    ) -> None:
        task = asyncio.run_coroutine_threadsafe(self._watch(handle, keys, after, held), self._loop)
        stop.listen(task.cancel)

    async def _watch(
        self,
        handle: Callable[[Changes], None],
        keys: str,
        after: int | None = None,
        held: Collection[str] = (),
    ) -> None:
        known = set(held)  # the keys the handler holds, so a whole replay that lacks one deletes it
        while True:
            client = None
            start, after = after, None  # a watch that starts again replays everything
            try:
                client = await nats.connect(
                    self._url, connect_timeout=_TIMEOUT_S, max_reconnect_attempts=-1, error_cb=log_nats_error
                )
                js = client.jetstream()
                kv = await js.create_key_value(config=self._kv_config)
                replay: dict[str, bytes | None] | None = {}
                async for entry in await kv.watch(keys) if start is None else self._written(js, keys, start):
                    if entry is None:  # the replay of what the bucket held ends here
                        first = replay or {}
                        # deleted while the watch was down; a replay after `start` holds its own deletes
                        gone = dict.fromkeys(known - first.keys()) if start is None else {}
                        applied = await asyncio.to_thread(self._hand, handle, {**first, **gone})
                        # A replay the handler did not apply keeps the old keys too, so a delete in it is handed again.
                        deleted = {key for key, value in {**first, **gone}.items() if value is None}
                        known -= deleted if applied else set()
                        known |= {key for key, value in first.items() if value is not None}
                        replay = None
                        continue
                    value = None if entry.operation in _GONE else entry.value
                    if replay is None:
                        applied = await asyncio.to_thread(self._hand, handle, {entry.key: value})
                        if value is not None:
                            known.add(entry.key)
                        elif applied:
                            known.discard(entry.key)
                    else:
                        replay[entry.key] = value
            except (NatsError, OSError, TimeoutError) as exc:
                logger.warning("bucket %s: the watch was lost: %s: %s", self._kv_config.bucket, type(exc).__name__, exc)
            finally:
                if client is not None:
                    await client.close()
            await asyncio.sleep(_RETRY_S)  # adr-exempt: retry

    async def _written(self, js: Any, keys: str, after: int) -> AsyncIterator[Any]:
        """What `kv.watch` hands, after the write numbered `after`, which it cannot do: each key written since, a delete
        too, a None after those already written, then each later write. It starts at a number, never a time, since the
        ordered consumer resumes at one after a gap."""
        prefix = f"$KV.{self._kv_config.bucket}."
        subscription = await js.subscribe(
            prefix + keys,
            stream=f"KV_{self._kv_config.bucket}",
            ordered_consumer=True,
            deliver_policy=DeliverPolicy.BY_START_SEQUENCE,
            config=ConsumerConfig(opt_start_seq=after + 1),
            inactive_threshold=5 * 60,  # as `kv.watch`: a short lost connection keeps the consumer
        )
        info = await subscription.consumer_info()
        replaying = bool(info.num_pending or subscription.delivered)
        if not replaying:
            yield None
        async for message in subscription.messages:
            operation = (message.headers or {}).get("KV-Operation")
            key = message.subject.removeprefix(prefix)
            yield SimpleNamespace(key=key, value=message.data, operation=operation)
            if replaying and not message.metadata.num_pending:
                replaying = False
                yield None

    @staticmethod
    def _hand(handle: Callable[[Changes], None], changes: Changes) -> bool:
        """Whether `handle` applied `changes`; a failure is logged, and the keys it leaves stay known for the next replay."""
        try:
            handle(changes)
        except Exception:
            logger.exception("a bucket change was not applied")
            return False
        return True
