"""Board hooks of written moves, run in order on notifier threads."""

import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING

from starpulse.actor.adapters.inbound import task_actor_shared as shared
from starpulse.actor.adapters.inbound.task_actor_shared import logger

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

_NOTICE_JOIN_S = 10.0
#: Most notifier threads running board hooks at once: a released hook waits up to a minute on a session start, so a
#: burst releasing many tasks serves this many of them at a time.
_NOTIFIERS = 8


class NoticesMixin:
    def _init_notices(self) -> None:
        self._notices: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self._notifiers: list[threading.Thread] = []

    def _notice(
        self: TaskActor,
        hook: Callable[[str], None],
        name: str,
        missed: str,
        on_failure: Callable[[], None] | None = None,
    ) -> None:
        """Queue the in-process wake of a task the actor just moved, to run after the move releases the actor's lock; a
        failure is logged, then `on_failure` runs."""
        self._hooked = True

        def run() -> None:
            try:
                hook(name)
            except Exception:  # the move stands; a wake is not part of the write
                logger.exception("task actor: %s %s", name, missed)
                if on_failure is not None:
                    on_failure()

        self._queue(name, run)

    def queued(self: TaskActor, name: str, run: Callable[[], None]) -> None:
        """`_queue` for a caller off the actor, which sees no failure to retry: a `run` the locked database refused runs
        again after each of `LOCK_BACKOFF_S`, ahead of the task's later calls."""

        def retrying() -> None:
            for delay in shared.LOCK_BACKOFF_S:
                try:
                    return run()
                except Exception as error:
                    if not (isinstance(error, shared.Raced) or "database is locked" in str(error)):
                        raise
                    # adr-exempt: retry
                    time.sleep(delay)
            run()

        self._queue(name, retrying)

    def _queue(self: TaskActor, name: str, run: Callable[[], None]) -> None:
        """Run `run` on a notifier thread, after the actor's lock is released: after the task's notices queued before
        it, and alongside other tasks' notices, so a batch of releases does not wait one hook timeout per task."""
        with self._noticing:
            if self._noticing_ended:
                return  # a stopped actor drains the notices it queued and takes no more
            lane = self._lanes.get(name)
            if lane is not None:
                lane.append((self._wall(), run))  # the notifier serving the task runs it after the ones ahead
                return
            self._lanes[name] = deque([(self._wall(), run)])
            self._notices.put(name)
            if len(self._notifiers) < _NOTIFIERS:
                notifier = threading.Thread(target=self._run_notices, name="task-actor-hooks", daemon=True)
                self._notifiers.append(notifier)
                notifier.start()
        self.turned.set()  # a quiet board takes no turn, so the kept metrics would miss this call

    def _run_notices(self: TaskActor) -> None:
        while (name := self._notices.get()) is not None:
            lane = self._lanes[name]
            while lane:
                try:
                    lane[0][1]()  # stays queued while it runs, so a hung one is still reported
                except Exception:
                    logger.exception("task actor: a queued hook raised; the hooks behind it still run")
                with self._noticing:
                    lane.popleft()
                    if not lane:
                        del self._lanes[name]
                self.turned.set()

    def _end_notices(self: TaskActor) -> None:
        """Run the notices already queued, then join the notifiers; a stop calls it."""
        with self._noticing:
            self._noticing_ended = True
            notifiers = tuple(self._notifiers)
            for _ in notifiers:
                self._notices.put(None)
        deadline = time.monotonic() + _NOTICE_JOIN_S
        for notifier in notifiers:
            notifier.join(timeout=max(0.0, deadline - time.monotonic()))
        for _ in self._enders:
            self._ends.put(None)  # after the notifiers, which queue ends
        for ender in self._enders:
            ender.join(timeout=max(0.0, deadline - time.monotonic()))
