"""A JetStream key-value bucket over `nats-py`: the `Bucket` port the pulls and runs workers keep their state through.

Puts and reads share the `Publisher` connection, so a call that cannot reach the server raises `Unavailable` and the next
one reconnects and declares the bucket again. A watch holds a connection of its own, so a put that drops the shared one
never silences it; it starts again, after a delay, when its connection or bucket is lost.
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import nats
from nats.errors import Error as NatsError
from nats.js.api import KeyValueConfig, StorageType
from nats.js.errors import NotFoundError

from starpulse.bridge.publisher import Publisher, log_nats_error
from starpulse.event_log.bucket import Changes
from starpulse.event_log.wake import StopEvent

logger = logging.getLogger(__name__)
_RETRY_S = 5.0
_TIMEOUT_S = 5.0
_GONE = ("DEL", "PURGE")


class JetStreamBucket(Publisher):
    def __init__(self, url: str, bucket: str, *, ttl: float | None = None) -> None:
        """`ttl` seconds after which a key not put again expires; none keeps each key until it is deleted."""
        super().__init__(url, bucket, [])
        self._url = url
        self._kv_config = KeyValueConfig(bucket=bucket, history=1, ttl=ttl, storage=StorageType.FILE)
        self._kv: Any = None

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

    def entries(self) -> dict[str, bytes]:
        async def read(_js: Any) -> dict[str, bytes]:
            watcher = await self._kv.watchall(ignore_deletes=True)
            found: dict[str, bytes] = {}
            try:
                async for entry in watcher:
                    if entry is None:  # the end of what the bucket holds now
                        return found
                    found[entry.key] = entry.value
            finally:
                await watcher.stop()
            return found

        return self.run(read)

    def watch(self, handle: Callable[[Changes], None], stop: StopEvent) -> None:
        task = asyncio.run_coroutine_threadsafe(self._watch(handle), self._loop)
        stop.listen(task.cancel)

    async def _watch(self, handle: Callable[[Changes], None]) -> None:
        known: set[str] = set()  # the keys the handler holds, so a replay that lacks one deletes it
        while True:
            client = None
            try:
                client = await nats.connect(
                    self._url, connect_timeout=_TIMEOUT_S, max_reconnect_attempts=-1, error_cb=log_nats_error
                )
                kv = await client.jetstream().create_key_value(config=self._kv_config)
                replay: dict[str, bytes | None] | None = {}
                async for entry in await kv.watchall():
                    if entry is None:  # the replay of what the bucket held ends here
                        gone = dict.fromkeys(known - (replay or {}).keys())  # deleted while the watch was down
                        applied = await asyncio.to_thread(self._hand, handle, {**(replay or {}), **gone})
                        # A replay the handler did not apply keeps the old keys too, so a delete in it is handed again.
                        known = {key for key, value in (replay or {}).items() if value is not None} | (
                            set() if applied else known
                        )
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

    @staticmethod
    def _hand(handle: Callable[[Changes], None], changes: Changes) -> bool:
        """Whether `handle` applied `changes`; a failure is logged, and the keys it leaves stay known for the next replay."""
        try:
            handle(changes)
        except Exception:
            logger.exception("a bucket change was not applied")
            return False
        return True
