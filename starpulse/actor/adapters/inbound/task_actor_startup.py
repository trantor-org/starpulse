"""The task actor's loop: the start pass, the facts it consumes, and the priority a fact has over a pass."""

import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound import task_actor_shared as shared
from starpulse.actor.adapters.inbound.task_actor_shared import _AT_WORK, _RESTARTED, _STOPPED, logger
from starpulse.actor.model import TaskTouched, Trigger
from starpulse.board.adapters.holder_idle import DISPATCHED
from starpulse.event_log import changes as fact_streams
from starpulse.event_log import readers
from starpulse.event_log.wake import StopEvent

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
    from starpulse.event_log.event_log import Entry, EventLog

#: Most seconds a pass over many tasks waits for the facts and changes pending before it takes its next task, so steady
#: traffic slows the pass down but never stops it.
_YIELD_S = 2.0
#: Most seconds such a pass waits for a merge webhook that waits for the lock, a hang guard: a merge is rare and moves
#: its task for an operator, so unlike steady traffic it is never outwaited.
_MERGE_YIELD_S = 30.0


class StartupMixin:
    def _init_startup(self) -> None:
        #: The one-shot timers a retry armed (`_later`), which `stop` cancels: none outlives the actor to run on a closed store.
        self._timers: set[threading.Timer] = set()
        self._timers_lock = threading.Lock()
        #: How many facts, task or move changes and projections wait for the lock or hold it; a pass over many tasks
        #: takes its next only when none does. `_events` is notified each time one ends.
        self._pending = 0
        self._pressed = threading.local()  # the bodies of `_pressing` the calling thread is inside
        #: Set once the start has indexed the open tasks and read their pull requests.
        self.indexed = threading.Event()

    def _retry_after(self: TaskActor, delay: float, fn: Callable[..., None], *args: Any) -> None:
        """Run `fn(*args)` once in `delay` seconds (`_later`), unless this actor's `stop` is set first: it cancels the
        timers armed, so none outlives the actor to run on a closed store."""
        with self._timers_lock:
            if self._halted is not None and self._halted.is_set():
                return
            self._timers = {timer for timer in self._timers if not timer.finished.is_set()}
            if timer := shared._later(delay, fn, *args):
                self._timers.add(timer)

    def _cancel_timers(self: TaskActor) -> None:
        with self._timers_lock:
            for timer in self._timers:
                timer.cancel()
            self._timers.clear()

    @contextmanager
    def _pressing(self: TaskActor) -> Iterator[None]:
        """Count the body as waiting for the lock or holding it, so a pass over many tasks yields to it."""
        with self._events:
            self._pending += 1
        self._pressed.count = getattr(self._pressed, "count", 0) + 1
        try:
            yield
        finally:
            self._pressed.count -= 1
            with self._events:
                self._pending -= 1
                self._events.notify_all()

    def _yield(self: TaskActor) -> None:
        """Wait, up to `_YIELD_S`, until no other fact, change or projection is pending (the caller's own never ends
        while it waits), then until no merge webhook is."""
        own = getattr(self._pressed, "count", 0)
        with self._events:
            self._events.wait_for(lambda: self._pending <= own, timeout=_YIELD_S)
            self._events.wait_for(lambda: not self._merging, timeout=_MERGE_YIELD_S)

    def _run(self: TaskActor, stop: StopEvent) -> None:
        self._feed.wait_replayed()
        changes = self._feed.follow_changes()
        with self._lock:
            tasks = self._feed.open_tasks()
            since = time.time()  # the rows just read hold every fact published before this
            memories = self._memories() if self._memories else {}
            with self._memory.batched():  # the first boot keeps every task's memory in one write, not one per task
                for agent in tasks:
                    self._index(agent, memories.get(agent["id"]))
            self._read_pulls()
            for agent in tasks:  # a turn open at the stop is open until a settle or an end is read
                lanes = (self._feed.roles.working, self._feed.roles.attention)
                if agent["state"] in lanes and self._mid_turn(agent["id"], _AT_WORK, frozenset({_STOPPED, DISPATCHED})):
                    self._turns_open.add(agent["id"])
            if (
                self._idle is not None
            ):  # a settle while down is replayed by `follow_holder_idle`; `confirm` spares a busy holder
                with self._memory.batched():
                    for agent in tasks:
                        if agent["state"] == self._feed.roles.working and (awaited := self._awaits(agent)):
                            self._memory.keep(agent["id"], awaited=awaited)
                for agent in tasks:
                    if agent["state"] != self._feed.roles.working:
                        continue
                    if self._mid_turn(agent["id"]):  # before any settle runs: `_awake` is empty until the tail is read
                        self._awake.add(agent["id"])
                    if self._mid_turn(agent["id"], _AT_WORK, frozenset({_STOPPED, DISPATCHED})):
                        self._at_work.add(agent["id"])
                    self._settle_busy_hold(agent["id"])  # a busy hold, which only an event ends, settles again
            for agent in tasks:
                if agent["state"] in self._timed_lanes:
                    self._rearm(agent["id"], memories.get(agent["id"]))
        self.indexed.set()
        try:
            self._exit_all(tasks, stop)
        except Exception:  # the changes below still have to be handled
            logger.exception("task actor: cannot send the phase exits the open tasks were owed at start")
        try:
            self._resume_dropped([agent["id"] for agent in tasks if agent["state"] == self._feed.roles.working])
        except Exception:
            logger.exception("task actor: cannot resume the open tasks a stop left owed at start")
        self.ready.set()
        if self._log is not None:
            self._follow_facts(self._log, changes, stop)

        def stopped() -> None:
            changes.put(("stop", {}))  # a stop wakes the wait below, which then sees it

        stop.listen(stopped)
        facts: deque[Any] = (
            deque()
        )  # held behind every change waiting: a record change or move never queues behind a backlog
        try:
            while not stop.is_set():
                self.turned.set()
                try:
                    kind, data = changes.get(block=not facts)
                except queue.Empty:
                    kind, data = "fact", facts.popleft()
                else:
                    if kind == "fact":
                        facts.append(data)
                        continue
                if kind in ("task", "move"):
                    handle = self._changed if kind == "task" else self._moved
                    try:
                        with self._pressing():
                            handle(data)
                    except Exception as error:  # one change must not end the actor
                        self._unhandled(kind, data["id"], error)
                elif kind == "fact" and not stop.is_set():  # one left unacked is delivered again after a restart
                    entry, finish = data
                    try:
                        with self._pressing():
                            self._fact(entry, entry.at < since)
                    except Exception:  # one fact must not end the actor; unacked, a restart delivers it again
                        logger.exception("task actor: cannot handle the %s entry %s", entry.stream, entry.event_id)
                        finish(False)
                    else:
                        finish(True)
        finally:
            stop.unlisten(stopped)
            self._end_notices()

    @staticmethod
    def _follow_facts(log: EventLog, changes: queue.Queue, stop: StopEvent) -> None:
        """Put each entry of the actor's consumer, with its `finish`, on the queue the actor thread reads. `finish` acks
        the entry when it was handled; either way the entry may be queued again by a later delivery."""
        facts = log.read(readers.TASK_ACTOR, readers.DURABLE[readers.TASK_ACTOR])

        queued: dict[int, Callable[[], None]] = {}  # the newest ack of each entry the actor thread has not yet finished
        held = threading.Lock()

        def received(entry: Entry, ack: Callable[[], None]) -> None:
            with held:
                fresh = entry.id not in queued
                queued[entry.id] = ack  # a redelivery's ack is the one the server still waits on
            if fresh:  # an entry still queued is not queued again: its redelivery only brings the newer ack

                def finish(handled: bool) -> None:
                    with held:
                        newest = queued.pop(entry.id)
                    if handled:
                        newest()

                changes.put(("fact", (entry, finish)))

        threading.Thread(target=facts.run_acked, args=(received, stop), name="task-actor-facts", daemon=True).start()

    def _fact(self: TaskActor, entry: Entry, missed: bool) -> None:
        """Act on one entry of the actor's consumer. A `missed` one was published before this start read the rows, so
        the index already holds what it changed and a comparison cannot see it: the tasks it names are derived outright.
        A later one of a pull request or a checks run is read here; the actor's own followers carry every other."""
        observed = self._clock()
        fields = entry.fields
        if entry.stream == fact_streams.CHECKS:
            self.reads.main_checked()
        elif entry.stream == fact_streams.PULLS:
            self.metrics.handoff.observe(max(0.0, time.time() - entry.at))
            keys = [(repo, number) for repo, number in fields["pulls"]]
            self._store.refresh(keys)  # the entry can be read before the saving thread has taken its own rows
            self._read_pulls_of(keys, missed, observed)
        elif not missed:
            return  # the feed's deltas and the policy follower handle one published while the actor runs
        elif entry.stream == fact_streams.TASKS:
            self._task_written(fields["task"], observed)
        elif entry.stream == fact_streams.POLICY:
            with self._lock:
                self._rewatch.update(self._seen)
            self.policy_written()
        elif task := fields.get("task"):
            with self._lock:
                if "phase_resumed" in self._waits.get(self._seen.get(task, ("",))[0], {}):
                    self.touch([TaskTouched(task, Trigger.ON_SUBSTATE_CHANGE, "phase_resumed")], observed)

    def _read_pulls_of(self: TaskActor, keys: Sequence[tuple[str, int]], missed: bool, observed: float) -> None:
        with self._lock:
            touched = self._read_pulls()
            if missed:
                for repo, number in keys:
                    touched |= self._by_pr.get(f"https://github.com/{repo}/pull/{number}", set())
                touched |= self._pin_held  # a pull request no task cites may be a pin bump
            self.touch(self._webhooks(touched, "pull request store saved"), observed)

    def _task_written(self: TaskActor, task: str, observed: float) -> None:
        """Derive a task written while the actor was down, and each task that depends on it."""
        with self._lock:
            name = self._feed.current_id(task)
            events = []
            if self._feed.task(name, lean=True) is None:
                self._forget(name)
            else:
                self._unsettle([name])
                events = [TaskTouched(name, Trigger.ON_SUBSTATE_CHANGE, "record")]
            self.touch(events + self._dependency_touched(self._dependents(name), name), observed)

    def _unhandled(self: TaskActor, kind: str, name: str, error: Exception) -> None:
        # a change the actor could not handle is a fault on its task naming the event, never repaired later
        logger.exception("task actor: cannot handle the %s change of %s", kind, name)
        try:
            with self._lock:
                agent = self._feed.task(name, lean=True)
                if agent is not None:
                    self._fault(agent, f"handle the {kind} change of {name}", error)
        except Exception:  # the fault itself must not end the actor
            logger.exception("task actor: cannot report the %s change of %s", kind, name)

    def _resume_dropped(self: TaskActor, names: Sequence[str]) -> None:
        """Resume each In Progress task a stop left owed its release hook or its session's revival, and bound again the
        start of a restart whose bound the stop lost."""
        memories = self._memories() if self._memories else None  # one read, not one per open task
        for name in names:
            try:
                kept = self._memory.of(name) if memories is None else memories.get(name) or {}
                if "restarting" in kept:
                    self._deadlines.arm(_RESTARTED + name, self._wall() + shared._START_BOUND_S)
                if {"release_due", "revive"} & kept.keys() and not self._session_live(name):
                    self._queue(name, lambda name=name: self._lose(name))
            except Exception:  # one task's failure leaves the others their resume
                logger.exception("task actor: cannot resume %s at start", name)
