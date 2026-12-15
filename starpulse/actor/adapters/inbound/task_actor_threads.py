"""The threads, queues and timers the task actor runs its hooks, ends and retries on: plumbing, no memory of a task."""

import queue
import threading
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

from starpulse.actor.adapters.inbound import task_actor_shared as shared
from starpulse.actor.adapters.inbound.task_actor_shared import logger

#: Most notifier threads running board hooks at once: a released hook waits up to a minute on a session start, so a
#: burst releasing many tasks serves this many of them at a time.
_NOTIFIERS = 8


class Hooks:
    """The board hooks of written moves: each task's run in the order queued, on notifier threads of their own, so a hook
    that runs a command for seconds holds back no other task's move."""

    def __init__(self, wall: Callable[[], float], turned: threading.Event) -> None:
        #: Each task's hooks, queued-at first and the running one included, until each returns.
        self.lanes: dict[str, deque[tuple[float, Callable[[], None]]]] = {}
        #: Guards `lanes`, `checking` and whether more hooks are taken.
        self.lock = threading.Lock()
        #: The tasks with a waiting-start check queued and not yet run.
        self.checking: set[str] = set()
        self.ended = False
        self._tasks: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self.threads: list[threading.Thread] = []
        self._wall = wall
        self._turned = turned

    def queue(self, name: str, run: Callable[[], None]) -> None:
        """Run `run` on a notifier thread, after the task's hooks queued before it, and alongside other tasks' hooks."""
        with self.lock:
            if self.ended:
                return  # a stopped actor drains the hooks it queued and takes no more
            lane = self.lanes.get(name)
            if lane is not None:
                lane.append((self._wall(), run))  # the notifier serving the task runs it after the ones ahead
                return
            self.lanes[name] = deque([(self._wall(), run)])
            self._tasks.put(name)
            if len(self.threads) < _NOTIFIERS:
                thread = threading.Thread(target=self._serve, name="task-actor-hooks", daemon=True)
                self.threads.append(thread)
                thread.start()
        self._turned.set()  # a quiet board takes no turn, so the kept metrics would miss this call

    def _serve(self) -> None:
        while (name := self._tasks.get()) is not None:
            lane = self.lanes[name]
            while lane:
                try:
                    lane[0][1]()  # stays queued while it runs, so a hung one is still reported
                except Exception:
                    logger.exception("task actor: a queued hook raised; the hooks behind it still run")
                with self.lock:
                    lane.popleft()
                    if not lane:
                        del self.lanes[name]
                self._turned.set()

    def end(self, deadline: float) -> None:
        """Run the hooks already queued, then join the notifier threads until `deadline` (monotonic)."""
        with self.lock:
            self.ended = True
            threads = tuple(self.threads)
            for _ in threads:
                self._tasks.put(None)
        for thread in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))


class Ends:
    """The ends of closed-lane sessions: each waits for its reap for seconds to minutes, so it never holds a hook thread."""

    def __init__(self) -> None:
        #: The failed ends each closed-lane task's `reap:` deadline has run again, cleared by an end that succeeds.
        self.retries: dict[str, int] = {}
        #: When each task's closed-lane end last launched, as the `state` bucket keeps it.
        self.launched: dict[str, float] = {}
        #: Per task, how often it left its closed lane: an end queued before one is skipped when it runs.
        self.cancelled: Counter[str] = Counter()
        self.turns: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)
        self._runs: queue.SimpleQueue[Callable[[], None] | None] = queue.SimpleQueue()
        self._threads: list[threading.Thread] = []

    def start(self, count: int) -> None:
        for _ in range(count):
            self._threads.append(threading.Thread(target=self._serve, name="task-actor-ends", daemon=True))
            self._threads[-1].start()

    def put(self, run: Callable[[], None]) -> None:
        self._runs.put(run)

    def empty(self) -> bool:
        return self._runs.empty()

    def _serve(self) -> None:
        while (run := self._runs.get()) is not None:
            run()

    def end(self, deadline: float) -> None:
        for _ in self._threads:
            self._runs.put(None)
        for thread in self._threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))


class Pressure:
    """How many facts, task or move changes and projections wait for the actor's lock or hold it: a pass over many tasks
    takes its next only when none does."""

    def __init__(self) -> None:
        self.events = threading.Condition(threading.Lock())
        self._pending = 0
        self._merging = 0
        self._pressed = threading.local()  # the bodies of `pressing` the calling thread is inside

    @contextmanager
    def pressing(self) -> Generator[None]:
        with self.events:
            self._pending += 1
        self._pressed.count = getattr(self._pressed, "count", 0) + 1
        try:
            yield
        finally:
            self._pressed.count -= 1
            with self.events:
                self._pending -= 1
                self.events.notify_all()

    @contextmanager
    def merging(self) -> Generator[None]:
        """Count the body as a merge webhook waiting for the lock or holding it."""
        with self.events:
            self._merging += 1
        try:
            yield
        finally:
            with self.events:
                self._merging -= 1
                self.events.notify_all()

    def yielding(self, pending_s: float, merging_s: float) -> None:
        """Wait, up to `pending_s`, until no other fact, change or projection is pending (the caller's own never ends
        while it waits), then, up to `merging_s`, until no merge webhook is."""
        own = getattr(self._pressed, "count", 0)
        with self.events:
            self.events.wait_for(lambda: self._pending <= own, timeout=pending_s)
            self.events.wait_for(lambda: not self._merging, timeout=merging_s)


class Retries:
    """The retries of what a locked or unanswering board refused: the tries of each task's locked write, the retry each
    task owes, and the one-shot timers they arm, which a stop cancels so none outlives the actor to run on a closed store."""

    def __init__(self, halted: Callable[[], bool]) -> None:
        #: The tries of each task's write the board refused as locked, whose next try waits off the lock.
        self.lock_tries: dict[str, int] = {}
        #: The resume or restart each task's `retry:` deadline runs again.
        self.owed: dict[str, Callable[[], None]] = {}
        self.timers: set[threading.Timer] = set()
        self._lock = threading.Lock()
        self._halted = halted

    def after(self, delay: float, fn: Callable[..., None], *args: Any) -> None:
        """Run `fn(*args)` once in `delay` seconds, unless the actor's stop is set first."""
        with self._lock:
            if self._halted():
                return
            self.timers = {timer for timer in self.timers if not timer.finished.is_set()}
            if timer := shared._later(delay, fn, *args):
                self.timers.add(timer)

    def cancel(self) -> None:
        with self._lock:
            for timer in self.timers:
                timer.cancel()
            self.timers.clear()
