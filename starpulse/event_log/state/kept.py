"""Worker state kept as JSON in the `state` bucket (`bucket.STATE`).

A value sits under its own key. A map sits as one key per entry under its name (`<name>.<entry>`), so writers in
separate processes never drop each other's entries. A key holds only `[-_=.A-Za-z0-9]`, so an entry's other characters,
its dots included, are written `=` and the hex of each of their UTF-8 bytes; an entry is always one key token.
"""

import json
import logging
import re
from collections.abc import Callable
from typing import Any

from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.wake import RETRY_DELAY, StopEvent

__all__ = ["entry_of", "follow", "keep", "keep_entry", "key", "load", "load_map", "swap_entry", "token"]

logger = logging.getLogger(__name__)

_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
_CODED = re.compile(r"(?:=[0-9a-f]{2})+")


def token(text: str) -> str:
    """`text` as one key token."""
    return _UNSAFE.sub(lambda m: "".join(f"={byte:02x}" for byte in m[0].encode()), text)


def key(name: str, entry: str) -> str:
    """The key of `entry` of the map `name`."""
    return f"{name}.{token(entry)}"


def _entry(token: str) -> str:
    return _CODED.sub(lambda m: bytes.fromhex(m[0].replace("=", "")).decode(), token)


def entry_of(name: str, key: str) -> str:
    """The entry of the map `name` that `key` holds (`key`'s reverse)."""
    return _entry(key.removeprefix(f"{name}."))


def _dumped(value: Any) -> bytes | None:
    return None if value is None else json.dumps(value).encode()


def load(bucket: Bucket, key: str) -> Any | None:
    """The value kept under `key`, None before one was. Raises `stream.Unavailable`."""
    raw = bucket.get(key)
    return None if raw is None else json.loads(raw)


def keep(bucket: Bucket, key: str, value: Any) -> None:
    """Keep `value` under `key`, or with None drop it: a key already gone is not deleted again, so its watchers hear
    nothing. Raises `stream.Unavailable`."""
    if (raw := _dumped(value)) is None:
        bucket.swap(key, lambda _held: None)
    else:
        bucket.put(key, raw)


def load_map(bucket: Bucket, name: str) -> dict[str, Any]:
    """Each entry kept under the map `name`, to its value. Raises `stream.Unavailable`."""
    return {entry_of(name, found): json.loads(raw) for found, raw in bucket.entries(f"{name}.>").items()}


def keep_entry(bucket: Bucket, name: str, entry: str, value: Any) -> None:
    """Keep `value` as `entry` of the map `name`, or with None drop the entry, leaving the others as they are."""
    keep(bucket, key(name, entry), value)


def swap_entry(bucket: Bucket, name: str, entry: str, change: Callable[[Any | None], Any | None]) -> None:
    """Replace `entry` of the map `name` with `change` of it, against any write between (`Bucket.swap`)."""
    bucket.swap(key(name, entry), lambda raw: _dumped(change(None if raw is None else json.loads(raw))))


def retried(changed: Callable[[], None], keys: str, stop: StopEvent) -> None:
    """Call `changed`, for what the bucket holds under `keys`, until it returns or `stop` is set. One that raises is
    logged and called again after `RETRY_DELAY`."""
    while not stop.is_set():
        try:
            changed()
            return
        except Exception:
            logger.exception("kept state: following %s failed; retrying", keys)
            # adr-exempt: retry
            stop.wait(RETRY_DELAY)


def follow(bucket: Bucket, keys: str, changed: Callable[[], None], stop: StopEvent) -> None:
    """Call `changed` once for what the bucket holds under `keys` (a key, or `<name>.>` for a map), then at each change
    of it, until `stop`, as `retried` calls it."""
    bucket.watch(lambda _changes: retried(changed, keys, stop), stop, keys)
