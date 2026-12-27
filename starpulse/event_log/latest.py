"""The `latest` bucket (`bucket.LATEST`), which holds each session row beside `machine_tasks`. No read is answered from it.

A session row sits under `harness.<task>` as the JSON of the agent a placer folds (`machine_fold.Placer`). A write goes
through the bucket's compare-and-set swap, so two processes placing one task's events lose neither step. What reads the
bucket is the copy that fills the table with the rows it lacks (`readmodel/copy_latest.py`), once at each start.

Each engine has one `Latest`. A process names its bucket once (`use`); an engine opened before that has none, and `of` says
so rather than write to none.
"""

import json
import threading
from collections.abc import Callable
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import Engine

from starpulse.event_log import kept
from starpulse.event_log.bucket import Bucket

__all__ = ["MACHINES", "Latest", "of", "use"]

#: The machines whose rows the bucket holds.
MACHINES = frozenset({"harness"})

_LATEST: WeakKeyDictionary[Engine, Latest] = WeakKeyDictionary()
_OPEN: list[Callable[[], Bucket]] = []
_OF = threading.Lock()  # opening a bucket takes a while: two threads asking for one engine's rows must open one


def use(open_bucket: Callable[[], Bucket]) -> None:
    """Have every engine this process opens from now on keep its latest rows in the bucket `open_bucket` returns, opened
    at the first use."""
    _OPEN[:] = [open_bucket]


def of(engine: Engine) -> Latest:
    """The latest rows of the database `engine` is open on."""
    with _OF:
        if (held := _LATEST.get(engine)) is None:
            if not _OPEN:
                raise RuntimeError("no bucket holds the latest rows: the process never called latest.use")
            held = _LATEST[engine] = Latest(_OPEN[0]())
        return held


class Latest:
    def __init__(self, bucket: Bucket) -> None:
        self._bucket = bucket

    def get(self, machine: str, task: str) -> dict[str, Any] | None:
        """The agent `machine` holds for `task`, read from the bucket itself: a caller that follows a write sees it."""
        raw = self._bucket.get(kept.key(machine, task))
        return None if raw is None else json.loads(raw)

    def agents(self, machine: str) -> dict[str, dict[str, Any]]:
        """Every agent `machine` holds in the bucket, by the task it is filed under, read once and not followed."""
        return {agent["id"]: agent for agent in map(json.loads, self._bucket.entries(f"{machine}.>").values())}

    def swap(self, machine: str, task: str, change: Callable[[dict[str, Any] | None], dict[str, Any] | None]) -> None:
        """Replace the agent `machine` holds for `task` with `change` of it (None when it holds none), dropping it when
        `change` returns None. A write by another process in between runs `change` again on that one."""

        def apply(raw: bytes | None) -> bytes | None:
            changed = change(None if raw is None else json.loads(raw))
            return None if changed is None else json.dumps(changed).encode()

        self._bucket.swap(kept.key(machine, task), apply)
