"""What the task actor remembers of a task between events, kept on the task's own record so a restart loses none of it."""

import copy
import hashlib
import logging
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from starpulse.board.model.writes import Written

logger = logging.getLogger(__name__)


def digest(key: Any) -> str:
    return hashlib.sha1(repr(key).encode()).hexdigest()[:12]


def _slot(key: Any) -> str:
    return "nudge" if key[:1] == ("nudge",) else "resume"


class TaskMemory:
    """The `actorMemory` mapping of each task's record: the resumes counted and the flags set.

    A task the board holds no record of, or cannot read, has none, and a write the board refuses is logged and leaves the memory as it
    was: the actor then acts on what the record held, as a restart would. A change kept while `deferring` (the caller holds
    the actor's lock) is written by the next `flush`, which the lock's release runs, so no pass waits on another's write;
    until it lands, every read answers the memory as kept."""

    def __init__(
        self,
        read: Callable[[str], Mapping[str, Any] | None],
        write: Callable[[str, dict[str, Any]], Written],
        write_all: Callable[[Mapping[str, Mapping[str, Any]]], Mapping[str, Written]] | None = None,
        deferring: Callable[[], bool] = lambda: False,
    ) -> None:
        self._read = read
        self._write = write
        self._write_all = write_all
        self._deferring = deferring
        self._held: dict[str, dict[str, Any]] | None = None
        self._before: dict[str, dict[str, Any]] = {}  # each held task's memory as it stood before the block
        #: Each task's memory kept and not yet written, which a read answers until its write lands.
        self._pending: dict[str, dict[str, Any]] = {}
        self._guard = threading.Lock()  # `_pending`, which a flush empties beside a pass that adds to it
        self._flushing = threading.Lock()  # one write at a time, each of the newest memory kept, so none lands stale
        #: How many flushes have landed: a record read before the last one may hold a memory it replaced.
        self.landed = 0

    def _record(self, name: str) -> Mapping[str, Any] | None:
        try:
            return self._read(name)
        except Exception as error:  # an unread board holds no memory: the actor acts as a fresh start would
            logger.warning("task actor: cannot read the memory of %s: %s", name, error)
            return None

    def _known(self, name: str) -> dict[str, Any] | None:
        """`name`'s memory as kept and not yet on its record: held in a block, else pending its write; None when neither."""
        held = self._held  # read once: a batch another thread ends sets it to None between a check and its use
        if held is not None and name in held:
            return held[name]
        with self._guard:
            return self._pending.get(name)

    def of(self, name: str, read_of_many: tuple[int, Mapping[str, Mapping[str, Any]]] | None = None) -> dict[str, Any]:
        """`name`'s memory: as kept and not yet written, else as `read_of_many` holds it, else read from its record.
        `read_of_many` is `landed` as it stood before the memories of many tasks were read, and those memories; a flush
        that landed since leaves them unused."""
        if (known := self._known(name)) is not None:
            return copy.deepcopy(known)
        if read_of_many and read_of_many[0] == self.landed and name in read_of_many[1]:
            return copy.deepcopy(dict(read_of_many[1][name]))
        return copy.deepcopy((self._record(name) or {}).get("actorMemory") or {})

    def over(self, read: Callable[[], Mapping[str, Mapping[str, Any]]]) -> dict[str, Mapping[str, Any]]:
        """What `read` returns of the records, each task's memory kept and not yet written in place of its own: the ones
        pending when the read began, so a flush landing during it cannot leave a record read before it standing."""
        with self._guard:
            pending = dict(self._pending)
        return {**read(), **pending}

    def has(self, name: str, flag: str) -> bool:
        return flag in self.of(name)

    def _next(self, name: str, **changes: Any) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """`name`'s memory as it stands and with each change set, a `None` removing its key; None when it is unread or
        would not change."""
        if (memory := self._known(name)) is None:
            if (record := self._record(name)) is None:
                return None
            memory = record.get("actorMemory") or {}
        kept = {key: copy.deepcopy(value) for key, value in {**memory, **changes}.items() if value is not None}
        return None if kept == memory else (memory, kept)

    def keep(self, name: str, **changes: Any) -> None:
        """Set each change of `name`'s memory in one write that a no-change leaves out."""
        if (next_ := self._next(name, **changes)) is None:
            return
        before, kept = next_
        if self._held is not None:
            self._before.setdefault(name, before)
            self._held[name] = kept
            return
        self._pend({name: kept})

    def _pend(self, memories: Mapping[str, dict[str, Any]]) -> None:
        if not memories:
            return
        with self._guard:
            self._pending.update(memories)
        if not self._deferring():
            self.flush()

    def flush(self) -> None:
        """Write each memory kept and not yet written, then answer it from the record again. A memory kept anew while the
        write ran is left for the flush that follows it."""
        with self._flushing:
            with self._guard:
                due = dict(self._pending)
            if not due:
                return
            try:
                for name, written in self._write_batch(due).items():
                    if not written.ok:
                        logger.warning("task actor: the memory of %s was not kept: %s", name, written.output)
            finally:
                with self._guard:  # counted before the memory leaves `_pending`, so no read falls to a stale record
                    self.landed += 1
                    for name, memory in due.items():
                        if self._pending.get(name) is memory:
                            del self._pending[name]

    @contextmanager
    def batched(self, given: Mapping[str, Mapping[str, Any]] | None = None) -> Iterator[None]:
        """Hold each `keep` made in the block, one task's changes merged, and write the memory of each task the block left
        changed in one call when it ends, or at the next `flush` while deferring. A block run by one thread at a time, as
        the actor's lock makes it; a board with no batch write writes each one by one, and a block inside one joins it.
        `given`, the memories the caller read with `over`, answers for their records, so only for a block no flush can
        land in."""
        if self._held is not None:
            yield
            return
        self._held = {name: dict(memory) for name, memory in (given or {}).items()}
        self._before = dict(self._held)
        try:
            yield
        finally:
            try:  # pending before the block lets go, so a read made off the lock sees what is about to be written
                self._pend({name: memory for name, memory in self._held.items() if memory != self._before[name]})
            finally:
                self._held, self._before = None, {}

    def _write_batch(self, held: Mapping[str, dict[str, Any]]) -> Mapping[str, Written]:
        """`held` in one call, or task by task when the board has no batch write or the batch raised (a locked store),
        which `_write` retries."""
        if self._write_all is not None:
            try:
                return self._write_all(dict(held))
            except Exception:
                logger.warning("task actor: the memory of %d tasks was not kept in one write", len(held), exc_info=True)
        return {name: self._write(name, memory) for name, memory in held.items()}

    def _tallies(self, name: str) -> dict[str, list[Any]]:
        """The `[progress digest, count]` of `name`'s nudge and of its resume, each counted apart from the other."""
        held = self.of(name).get("resumes")
        return held if isinstance(held, dict) else {}

    def resumes(self, name: str, key: Any) -> tuple[bool, int]:
        """Whether the resumes counted on `name` were counted at `key`'s progress, and how many (none at another)."""
        held = self._tallies(name).get(_slot(key))
        if not held:
            return True, 0
        same = held[0] == digest(key)
        return same, held[1] if same else 0

    def count(self, name: str, key: Any, resumes: int, **changes: Any) -> None:
        """Count at `key`, keeping `changes` in the same write."""
        self.keep(name, resumes={**self._tallies(name), _slot(key): [digest(key), resumes]}, **changes)
