"""The task actor's loop: the start pass, the facts it consumes, and the priority a fact has over a pass."""

import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound import shared
from starpulse.actor.adapters.inbound.shared import _RESTARTED, logger, one_pass
from starpulse.actor.model import TaskTouched, Trigger
from starpulse.actor.model.derivation import SESSION_DISPATCHED, SESSION_SETTLED, SessionEvent, held_answer
from starpulse.actor.model.session_memory import AT_WORK, STOPPED
from starpulse.contracts.pulls.pull_urls import pull_url
from starpulse.contracts.sessions.account_pick import OutWarning
from starpulse.contracts.sessions.signals import waiting
from starpulse.event_log.log import changes as fact_streams
from starpulse.event_log.readers import readers
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.history.model.liveness import HARNESS

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
    from starpulse.event_log.log.event_log import Entry, EventLog

#: Most seconds a pass over many tasks waits for the facts and changes pending before it takes its next task, so steady
#: traffic slows the pass down but never stops it.
_YIELD_S = 2.0
#: Most seconds such a pass waits for a merge webhook that waits for the lock, a hang guard: a merge is rare and moves
#: its task for an operator, so unlike steady traffic it is never outwaited.
_MERGE_YIELD_S = 30.0
#: The open tasks whose rows and memories the start reads together before arming them.
_ARM_BATCH = 50


class StartupMixin:
    def _owe(self: TaskActor, lane: str, what: str, again: Callable[[], None], after: float | None = None) -> None:
        """Run `again` on `lane`'s notifier once `after` seconds pass, `Deadlines`' own retry delay when none is given.
        `what` tells the calls of one lane apart: owing the same again replaces the call, so the deadline stays one."""
        key = f"{shared._OWED}{lane}:{what}"
        self._retries.later[key] = (lane, again)
        self._deadlines.arm(key, self._wall() + (self._deadlines.retry if after is None else after))

    @contextmanager
    def _pressing(self: TaskActor) -> Generator[None]:
        """Count the body as waiting for the lock or holding it, so a pass over many tasks yields to it."""
        with self._pressure.pressing():
            yield

    def _yield(self: TaskActor) -> None:
        """Wait, up to `_YIELD_S`, until no other fact, change or projection is pending (the caller's own never ends
        while it waits), then until no merge webhook is."""
        self._pressure.yielding(_YIELD_S, _MERGE_YIELD_S)

    @contextmanager
    def replaying(self: TaskActor) -> Generator[None]:
        """Hold the lock over the follower's replay of what happened while the actor was down: it waits for the
        actor's other work once, not before each call, of which it makes several per task closed in the last day. That
        work waits for the whole replay, its reads included; a merge webhook only for the call in progress (`reading`,
        `let_merges_in`)."""
        with self._pressing(), self._lock, self._lock.reserved():
            yield

    @contextmanager
    def reading(self: TaskActor) -> Generator[None]:
        """Give up the lock `replaying` holds to a merge webhook while the body reads, then take it back behind any."""
        self._lock.release()
        try:
            yield
        finally:
            self._pressure.yielding(0, _MERGE_YIELD_S)
            self._lock.acquire()

    def let_merges_in(self: TaskActor) -> None:
        """Between two calls of the replay, let a merge webhook that waits for the lock have it. `replaying` keeps
        everything else out, so steady traffic never stretches the replay."""
        if self._pressure.merge_waiting():
            with self.reading():
                pass

    # Its background work holds a merge in any lane, and the follower replays no settle of a Review or Waiting task.
    def _read_missed_settle(self: TaskActor, name: str) -> None:
        trail = (self._feed.machine_task(HARNESS, name) or {}).get("trail") or []
        settle = next((step for step in reversed(trail) if step["event"] == SESSION_SETTLED), None)
        last_session_event = self._session_of(name)
        if settle is None or (last_session_event and settle["at"] <= last_session_event.at):
            return
        data = settle.get("data") or {}
        missed = SessionEvent(
            SESSION_SETTLED,
            str(data.get("session") or ""),
            settle["at"],
            seq=(last_session_event.seq if last_session_event else 0) + 1,
            waiting=waiting(data),
        )
        self._memory.keep(name, session_event=list(missed))

    def _run(self: TaskActor, stop: StopEvent) -> None:
        self._feed.wait_replayed()
        changes = self._feed.follow_changes()
        tasks = self._feed.open_tasks()  # the longest read of the start: a webhook never waits on it
        with self._lock:
            since = time.time()  # the rows just read hold every fact published before this
            memories = self._memories() if self._memories else {}
            # one write for every task's memory, and each answered from `memories`: no record is read under this hold
            with self._memory.batched(memories):
                for agent in tasks:
                    self._index(agent, memories.get(agent["id"]))
                self._read_pulls()
                merged = sorted(  # a merge this first read finds changes no later comparison, so it is derived below
                    {
                        name
                        for url, names in self._open.by_pr.items()
                        if self._open.pull_states[url][0] == "MERGED"
                        for name in names
                    }
                )
                for agent in tasks:  # a turn open at the stop is open until a settle or an end is read
                    lanes = (self._feed.roles.working, self._feed.roles.attention)
                    ships = bool(agent.get("prs"))  # its holder's work holds its merge in any lane
                    mid = (agent["state"] in lanes or ships) and self._mid_turn(
                        agent["id"], AT_WORK, frozenset({STOPPED, SESSION_DISPATCHED})
                    )
                    self._memory.keep(agent["id"], turn_open=True if mid else None)
                    if ships and agent["state"] != self._feed.roles.working:
                        self._read_missed_settle(agent["id"])
                if (
                    self._idle is not None
                ):  # a settle while down is replayed by `follow_holder_idle`; `confirm` spares a busy holder
                    for agent in tasks:
                        if agent["state"] == self._feed.roles.working and (awaited := self._awaits(agent)):
                            self._memory.keep(agent["id"], awaited=awaited)
                    for agent in tasks:
                        if agent["state"] != self._feed.roles.working:
                            continue
                        working = self._mid_turn(agent["id"], AT_WORK, frozenset({STOPPED, SESSION_DISPATCHED}))
                        self._memory.keep(agent["id"], at_work=True if working else None)
                        self._settle_busy_hold(agent["id"])  # a busy hold, which only an event ends, settles again
        self._arm_all(tasks)
        for name in merged:  # before `indexed`, after which the replay of missed events holds the lock
            self._derive_merged(name)
        self.indexed.set()
        try:
            self.block_waiting([agent["id"] for agent in tasks if agent["state"] == self._feed.roles.waiting])
        except Exception:  # the phase exits and resumes below are still owed
            logger.exception("task actor: cannot record the open incidents on the Waiting tasks at start")
        try:
            waiting = (agent for agent in tasks if agent["state"] == self._feed.roles.waiting)
            for milestone in sorted({agent["milestone"] for agent in waiting} - {""}):
                self.link_milestone(milestone)
        except Exception:
            logger.exception("task actor: cannot bring the milestone dependencies up to date at start")
        try:
            self._exit_all(tasks, stop)
        except Exception:  # the changes below still have to be handled
            logger.exception("task actor: cannot send the phase exits the open tasks were owed at start")
        try:
            working = [agent["id"] for agent in tasks if agent["state"] == self._feed.roles.working]
            parked = [agent["id"] for agent in tasks if agent["state"] == self._feed.roles.attention]
            owed = self._submit_owed([*working, *parked])
            self._resume_dropped([name for name in working if name not in owed])
            self._reopen_parked([name for name in parked if name not in owed])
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

    def _arm_all(self: TaskActor, tasks: Sequence[dict[str, Any]]) -> None:
        """Arm each open task, the rows and memories of `_ARM_BATCH` of them read together, so a write landing while
        they are armed makes only the rest of its batch read one by one."""
        for first in range(0, len(tasks), _ARM_BATCH):
            batch = tasks[first : first + _ARM_BATCH]
            with self._feed.pinned_rows():
                self._feed.hold_rows([agent["id"] for agent in batch])
                landed = self._memory.landed  # before the read: a write landing during it leaves it unused
                memories = dict(self._memories()) if self._memories else {}
                for agent in batch:
                    self._arm_open(agent["id"], (landed, memories))

    def _arm_open(self: TaskActor, name: str, read_of_many: tuple[int, dict[str, Mapping[str, Any]]]) -> None:
        """Arm one open task's timers and owner start in a hold of the lock of its own, its rows and record read before
        it, so a merge webhook never waits on the start's reads. `read_of_many` (`TaskMemory.of`) answers for the record
        until a task is written, which empties it."""
        with one_pass():
            self._feed.task(name, lean=True)
            self._memory.of(name, read_of_many)
            self._yield()
            with self._lock:
                if self._feed.repin():  # a task moved while this waited is read again, else armed for the lane it left
                    read_of_many[1].clear()
                if (agent := self._feed.task(name, lean=True)) is None:  # gone since the start read it
                    return
                pending = self._memory.of(name, read_of_many).get("turning_away") or {}
                for session, taken in pending.items():  # those not done before this start
                    self._turn_away(name, session, taken)
                if owed := self._memory.of(name, read_of_many).get("out_owed"):  # a stop left the comment unwritten
                    self.queued(name, partial(self._say_out, name, OutWarning(*owed)))
                if agent["state"] in self._timed_lanes:
                    self._rearm(name, self._memory.of(name, read_of_many))
                self._arm_phase(name, agent)  # its deadline is in memory, and no fact need come to derive it
                self._arm_silence(name, agent)
                self._owner_ready(agent)
                kept = self._memory.of(name, read_of_many)
                if "paused" in kept:  # an earlier run's: its account may have reset, or the board switch, since
                    self._paused_tasks.add(name)
                    self.queued(name, partial(self._judge_paused_again, name))
                if ended := kept.get("ending"):
                    try:
                        self._end_held(name, str(ended))
                    except Exception:  # the mark stays for the next start, and the other tasks start
                        logger.exception("task actor: cannot answer the end of %s at start", name)
                # the stop lost the bound on a restart whose resume never answered, which alone still parks it
                if kept.get("resume_unanswered") and "restarting" in kept:
                    self._deadlines.arm(_RESTARTED + name, self._wall() + self._limits.attach_s)

    def _derive_merged(self: TaskActor, name: str) -> None:
        """Derive one task whose pull request is merged, in a hold of the lock of its own, as its merge webhook would."""
        try:
            self._yield()
            with self._lock:
                self._end_on_pulls([name])
                self.touch(self._webhooks([name], "pull request merged at start"))
        except Exception:  # one task's failure leaves the others their derivation
            logger.exception("task actor: cannot derive %s on its merged pull request at start", name)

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
        elif entry.stream == fact_streams.TASKS and not missed:
            self._count_write(entry)  # the feed's delta derives it
            self._touch_completed(fields["task"], observed)  # but no delta derives a completed task
        elif not missed:
            return  # the feed's deltas and the policy follower handle one published while the actor runs
        elif entry.stream == fact_streams.TASKS:
            self._task_written(fields["task"], observed)
        elif entry.stream == fact_streams.POLICY:
            with self._lock:
                self._rewatch.update(self._open.seen)
            self.policy_written()
        elif task := fields.get("task"):
            with self._lock:
                state = self._open.seen.get(task, ("",))[0]
                if fact := self._raised_fact(state, fields.get("machine")):
                    self.touch([TaskTouched(task, Trigger.ON_SUBSTATE_CHANGE, fact)], observed)

    def _read_pulls_of(self: TaskActor, keys: Sequence[tuple[str, int]], missed: bool, observed: float) -> None:
        with self._lock:
            touched = self._read_pulls() | self._hear_saved_pulls([number for _, number in keys])
            if missed:
                for repo, number in keys:
                    touched |= self._open.by_pr.get(pull_url(self._feed.changes, repo, number), set())
                touched |= self._holding("pin_held")  # a pull request no task cites may be a pin bump
            self.touch(self._webhooks(touched, "pull request store saved"), observed)

    def _touch_completed(self: TaskActor, task: str, observed: float) -> None:
        with self._lock:
            if self._feed.is_archived(name := self._feed.current_id(task)):
                self.touch([TaskTouched(name, Trigger.ON_SUBSTATE_CHANGE, "record")], observed)

    def _task_written(self: TaskActor, task: str, observed: float) -> None:
        """Derive a task written while the actor was down, and each task that depends on it."""
        with self._lock:
            name = self._feed.current_id(task)
            if self._feed.task(name, lean=True) is None:
                self._forget(name)
            else:
                self._unsettle([name])
            # a completed task is not open, yet its derivation carries out its move request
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

    def _reopen_parked(self: TaskActor, names: Sequence[str]) -> None:
        """Reopen the session of each Needs attention task that has none, unless its one reopen is spent."""
        memories = self._memories() if self._memories else None
        for name in names:
            try:
                kept = self._memory.of(name) if memories is None else memories.get(name) or {}
                # an unanswered reopen's retry ended with the actor that held it, so it is asked again here
                if kept.get("reopened") in (None, "unanswered") and self._unheld(name):
                    self._queue(name, lambda name=name: self._lose(name, resumed=None, reopened=None))
            except Exception:  # one task's failure leaves the others their session
                logger.exception("task actor: cannot reopen %s at start", name)

    def _submit_owed(self: TaskActor, names: Sequence[str]) -> set[str]:
        """Send each answer a stop left owed to a task's holder, and return the tasks owed one. A Needs attention task is
        owed only one that keeps it there (`held_answer`): for any other its session is not started to act."""
        memories = self._memories() if self._memories else None  # one read, not one per open task
        kept = {name: self._memory.of(name) if memories is None else memories.get(name) or {} for name in names}
        owed: set[str] = set()
        for name in names:
            if not kept[name].get("answer_due"):
                continue
            try:
                if not self._hears_answer(name):
                    continue
                with self._lock:
                    # the resume that would have followed its stop went with the process, so nothing waits on one
                    self._memory.keep(name, restarting=None, resumed=None)
                self._queue(name, partial(self._submit_answer, name))
            except Exception:  # one task's failure leaves the others theirs
                logger.exception("task actor: cannot send %s its owed answer at start", name)
            owed.add(name)  # a failed one too: it is not resumed or reopened without its answer
        return owed

    def _hears_answer(self: TaskActor, name: str) -> bool:
        agent = self._feed.task(name, lean=True)  # a listed task's criteria do not say how each is proven
        return agent is not None and (agent["state"] == self._feed.roles.working or held_answer(agent) is not None)

    def _resume_dropped(self: TaskActor, names: Sequence[str]) -> None:
        """Resume each In Progress task a stop left owed its release hook or its session's revival, and bound again the
        start of a restart whose bound the stop lost."""
        memories = self._memories() if self._memories else None  # one read, not one per open task
        for name in names:
            try:
                kept = self._memory.of(name) if memories is None else memories.get(name) or {}
                if "restarting" in kept:
                    self._deadlines.arm(_RESTARTED + name, self._wall() + self._limits.attach_s)
                if {"release_due", "revive"} & kept.keys() and not self._session_live(name):
                    self._queue(name, lambda name=name: self._lose(name))
            except Exception:  # one task's failure leaves the others their resume
                logger.exception("task actor: cannot resume %s at start", name)
