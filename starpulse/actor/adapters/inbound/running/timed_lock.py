"""The task actor's re-entrant lock, timing each caller's outermost hold of it and each wait behind another caller."""

import logging
import re
import sys
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from types import CodeType

from prometheus_client import Counter, Histogram

__all__ = ["TimedLock"]

logger = logging.getLogger(__name__)

#: The class a method sits in: the task actor or one of the concern mixins it is built from.
_OWNER = re.compile(r"^(?:TaskActor|\w+Mixin)\.")


def _caller(code: CodeType) -> str:
    return _OWNER.sub("", code.co_qualname).replace(".<locals>.", ".")


class TimedLock:
    """A re-entrant lock that names each outermost hold after the function that took it. A wait is counted against the
    holder seen as it began, so one spanning several holds names the first. `released` runs on the releasing thread
    after each outermost hold ends, outside the lock: the writes a pass deferred. While a caller keeps the lock
    `reserved`, only it and a thread `passes` admits take it."""

    def __init__(
        self,
        clock: Callable[[], float],
        holds: Histogram,
        blocked: Counter,
        released: Callable[[], None] = lambda: None,
        passes: Callable[[], bool] = lambda: False,
    ) -> None:
        self._lock = threading.RLock()
        #: Wakes the threads a reservation holds back. It waits on `_lock` itself, so it is no second lock.
        self._unreserved = threading.Condition(self._lock)
        self._passes = passes
        #: The thread `reserved` keeps the lock for, 0 for none.
        self._reserver = 0
        self._clock = clock
        self._released = released
        #: The nesting depth, holder, owning thread and start of the current hold, each written only by the thread
        #: holding the lock.
        self._depth = 0
        self._holder = ""
        self._owner = 0
        self._since = 0.0
        self._holds = holds
        #: Seconds each (waiter, holder) pair spent blocked, added to by the waiter once it holds the lock.
        self._blocked = blocked

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        return self._acquire(_caller(sys._getframe(1).f_code), blocking, timeout)

    def __enter__(self) -> None:
        self._acquire(_caller(sys._getframe(1).f_code), True, -1)

    def __exit__(self, *_: object) -> None:
        self.release()

    @contextmanager
    def reserved(self) -> Generator[None]:
        """Keep the lock for the calling thread, which holds it, until the body ends: while it releases the lock inside
        the body, only a thread `passes` admits takes it."""
        self._reserver = threading.get_ident()
        try:
            yield
        finally:
            self._reserver = 0
            self._unreserved.notify_all()

    def _held_back(self) -> bool:
        """Whether the calling thread, which has just taken the underlying lock, must leave it to its reserver."""
        return not self._depth and self._reserver not in (0, threading.get_ident()) and not self._passes()

    def _acquire(self, caller: str, blocking: bool, timeout: float) -> bool:
        waited: tuple[tuple[str, str], float] | None = None
        if not self._lock.acquire(blocking=False):  # a nested take never blocks, so only another caller's hold does
            waited = (caller, self._holder), self._clock()
            if not (blocking and self._lock.acquire(timeout=timeout)):
                return False
        if self._held_back():
            waited = waited or ((caller, self._holder), self._clock())
            left = None if timeout < 0 else max(0.0, timeout - (self._clock() - waited[1]))
            if not (blocking and self._unreserved.wait_for(lambda: not self._held_back(), left)):
                self._lock.release()
                return False
        if waited:
            self._blocked.labels(*waited[0]).inc(self._clock() - waited[1])
        self._depth += 1
        if self._depth == 1:
            self._holder, self._owner, self._since = caller, threading.get_ident(), self._clock()
        return True

    def owned(self) -> bool:
        """Whether the calling thread holds the lock."""
        return self._owner == threading.get_ident()

    def release(self) -> None:
        self._depth -= 1
        outermost = not self._depth
        if outermost:
            self._owner = 0
            self._holds.labels(self._holder).observe(self._clock() - self._since)
        self._lock.release()
        if outermost:
            try:
                self._released()
            except Exception:  # raised out of the `with`, it would hide what its body raised
                logger.exception("the work after a hold of the task actor's lock failed")
