"""What a change of a task's record or of the board's watches touches in the actor's indexes."""

import re
from collections import deque
from collections.abc import Collection, Iterable, Mapping
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.shared import (
    _ASK,
    _LAUNCH,
    _LIMIT,
    _RETRY,
    _STARTED,
    _lint_record,
    _view,
    logger,
    one_pass,
)
from starpulse.actor.adapters.inbound.waiting.milestone_links import LINKED
from starpulse.actor.adapters.outbound.task_memory import digest
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.actor.model import met as criteria
from starpulse.actor.model.move_rules import reads_field, watches_field
from starpulse.board.model import start_criteria
from starpulse.board.model.bindings import Watches
from starpulse.event_log.metrics import sieve

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.remembering.index import View
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
    from starpulse.event_log.log.event_log import Entry

#: How many record changes of a task a write handled after them can still pair with.
_PAIRED = 8
#: What a comment or a description write alone raises, which the view does not show: a fact reading one of these is
#: derived on such a write.
_COMMENTED = ("unused_answer", "owed_criteria", *derivation.REQUESTS)


def _reading(waits: Mapping[str, Mapping[str, str]], field: str) -> set[str]:
    return {lane for lane, facts in waits.items() if any(reads_field(fact, field) for fact in facts)}


class RecordsMixin:
    def _viewed(self: TaskActor, agent: dict[str, Any]) -> View:
        """`_view` of `agent` under the board's merge holds, whose answer a change of any field they test may turn."""
        return _view(agent, self._merge_hold(agent))

    def _index(self: TaskActor, agent: dict[str, Any], memory: Mapping[str, Any] | None = None) -> None:
        """Take `agent`'s lane, dependencies, pull requests and checked criteria into the indexes; `memory` is its memory
        when the caller read it with the rest, else it is read here."""
        name = agent["id"]
        for url in self._open.seen.get(name, ("", (), (), ()))[2]:
            self._open.by_pr.get(url, set()).discard(name)
        self._open.seen[name] = self._viewed(agent)
        memory = self._memory.of(name) if memory is None else memory
        left = memory.get("lane_entered", [""])[0]
        if left != agent["state"]:
            if left:  # a task the actor first meets has no entry it saw: a restart re-reads each one
                self._forget_reopened(name, agent["state"])
            entered = agent.get("entered") or 0.0
            kept: dict[str, Any] = {"lane_entered": [agent["state"], entered], "left": left}
            roles = self._feed.roles
            if left == roles.working:  # its nudges and resumes are counted afresh at the next visit
                kept.update(resumes=None, restarted=None, revive=None, nudged=None)
            # an answer out of Needs attention is no new delivery: work merged while parked stays shipped
            if agent["state"] == roles.working and left != roles.attention:
                # a policy's send-back keeps it at the Review entry: a merge made since, read late, still closes the task
                kept["work_floor"] = memory["lane_entered"][1] if left and memory.get("sent_back") else entered
            elif agent["state"] not in (roles.working, roles.attention):
                kept["work_floor"] = None
            closed = (roles.done, roles.final)
            if agent["state"] in closed:
                kept["reopen_summary"] = None
            elif left in closed:  # the summary it closed on proves nothing again
                kept["reopen_summary"] = (agent.get("final_summary") or "").strip()
            if agent["state"] != roles.waiting:  # read from the lane itself: a late lane event would drop a newer park
                kept["parked_by"] = None
            if left == roles.waiting:  # a task filed into the milestone from now on is not one it waits on
                kept[LINKED] = None
            # a restart wanted in one stay In Progress is not the next's, nor is what held the task in the lane it left
            self._memory.keep(
                name, restart=None, refused=None, dispatch_refused=None, hold=None, sent_back=None, **kept
            )
        self._watch(name, agent)
        for url in agent.get("prs", ()):
            self._open.by_pr.setdefault(url, set()).add(name)

    def _changed(self: TaskActor, data: dict[str, Any]) -> None:
        """Re-derive what a change of one task's record touches, then count each write of the task (`_count_write`)
        that the change follows: one at or before the row version the change read, `version` (none: a change no
        write made)."""
        name = data["id"]
        outcome = self._rederived(name, data["agent"], self._remembered(name, data))
        paired, waiting = self._outcomes.setdefault(name, (deque(maxlen=_PAIRED), []))
        if (version := data.get("version", 0)) <= (paired[-1][0] if paired else 0):
            return  # a redraw of a version already handled was made by no write of its own
        paired.append((version, outcome))
        due = [written for written in waiting if written.get("version", 0) <= version]
        waiting[:] = [written for written in waiting if written.get("version", 0) > version]
        for written in due:
            self._count(name, written, outcome)

    def _remembered(self: TaskActor, name: str, data: Mapping[str, Any]) -> bool:
        """Whether the change is one write of the task's memory alone, which only the actor writes: the row version one
        past the last change read, with the memory there (`memory`, its digest) changed. A change folding two writes, or
        one the feed told without them, is none."""
        version, memory = data.get("version", 0), data.get("memory")
        last = self._open.memories.get(name)
        if memory is None or (last is not None and version <= last[0]):
            return False
        self._open.memories[name] = (version, memory)
        return last is not None and version == last[0] + 1 and memory != last[1]

    @one_pass()
    def _rederived(self: TaskActor, name: str, agent: dict[str, Any] | None, remembered: bool) -> str:
        """Re-derive what a change of one task's record touches: the task itself when its lane, dependencies, pull
        requests or checked criteria changed, and the tasks depending on it when its lane or checked criteria did: a
        dependency stays open for criteria its dependent may not need. A lane a comment alone can move derives on any
        other change but the actor's own memory write (`remembered`). Say what the change led to."""
        observed = self._clock()
        if agent is not None:
            if self._quiet(name, agent, remembered):
                return "quiet"
            self._memory.of(name)  # its record is read here, not under the lock: the pass answers from this read
        with self._lock:
            before = self._open.seen.get(name)
            if agent is None:  # merged or gone: the tasks that waited on it may now proceed
                self._forget(name)
                self.touch(self._dependency_touched(self._dependents(name), name), observed)
                return "derived"
            read_lane, since = self._memory.of(name).get("lane_entered") or (agent["state"], 0.0)
            if agent["state"] != read_lane and derivation.entered(agent) < since:
                return "quiet"  # drawn before a move already read: indexing it would make that move happen again
            regated = self._watch(name, agent)
            held = self._memory.of(name).get("lint_held")
            repaired = held is not None and held != digest(_lint_record(agent))
            if repaired:
                self._memory.keep(name, lint_held=None, refused=None, hold=None)
            rearmed = agent["state"] in self._timed_lanes and tuple(
                start_criteria.expect_dates(agent["start_criteria"])
            ) != self._open.dates.get(name, ())
            waits = self._waits.get(agent["state"], {})
            pushable = not remembered and any(
                reads_field(fact, *_COMMENTED) for fact in waits
            )  # a comment leaves the view as it was
            if before == (now := self._viewed(agent)) and not (repaired or rearmed or regated or pushable):
                return "quiet"
            unsettled = before == now and (pushable or regated)
            if pushable or regated:
                # A comment or a changed gate is no digest fact: a settled Waiting task derives again to read it, even
                # beside a change of the view, which a pass may have read and settled on before this delta told of it.
                self._unsettle([name])
            self._index(agent)
            if before and before[5] and not now[5] and self._limit_stop(name):  # unfrozen: its stop may be answered now
                self.queued(name, partial(self._send_limit, name))
            lane = before is None or before[0] != now[0]
            old = before[-1] if before else ""
            if old and old != now[-1]:
                self.link_milestone(old)
                self.milestone_settled(old, name, left=True)
            # a task that joins it, or a follower that parks on it, brings its dependencies up to date
            if now[-1] and (old != now[-1] or (now[0] == self._feed.roles.waiting and (lane or regated))):
                self.link_milestone(now[-1])
            events = [TaskTouched(name, Trigger.ON_ENTRY, now[0])] if lane else []
            if before is not None and lane:
                events.append(TaskTouched(name, Trigger.ON_EXIT, before[0]))
            if not lane:
                events.append(TaskTouched(name, Trigger.ON_SUBSTATE_CHANGE, "record"))
            if before is None or before[0] != now[0]:
                working = self._feed.roles.working
                # the launch, revive or release resume of a move in waits for room across the record change telling of it;
                # a release is `admitted` until its rule's wake makes it `release_due`
                verb = self._waiting_verb(name)
                admitted = verb == "resume" and self._memory.has(name, "admitted")
                owed = verb in (_LAUNCH, "revive") or admitted or self._memory.has(name, "release_due")
                # the scheduler may read a task's move into Ready before this actor does: that move keeps its pick
                keeps = now[0] == working and (owed or verb == _ASK)  # an asked start waits for its move into work only
                # an entry older than the ask is heard late: the asker saw that lane, so it withdraws nothing
                keeps = keeps or self._asked_since(name, derivation.entered(agent))
                if verb == _LIMIT:  # the lane entered decides whether its stop still moves
                    self.queued(name, lambda: self._send_limit(name))
                elif not keeps and not self._picked_in(name, now[0]):
                    self._stop_waiting(name, verb)  # a start kept since that read is its sender's
                left_ready = verb is None and before is not None and before[0] == self._feed.roles.ready
                if left_ready and now[0] != working and not self._pending(name):
                    self._end_unmade(name)  # what a pick dropped for want of a slot left is given up
                if before is not None and before[0] == working:
                    self.capacity_changed()  # the task left In Progress: its slot is free
                kept: dict[str, Any] = {"tries": None, "unready": None}
                if now[0] != working:
                    kept.update(busy=None, resumes=None, revive=None, released_visit=None)
                roles = self._feed.roles
                # a start from Ready carries no held line, so the session that took the task is sent them here; the exit
                # from Waiting has its wake and from Needs attention its move's effect
                newly_staffed = before is not None and roles.staffed(now[0]) and not roles.staffed(before[0])
                if newly_staffed and before[0] not in (roles.waiting, roles.attention):
                    self._send_held(name)
                if now[0] not in (working, roles.attention):  # a parked settle is still held on what it awaits
                    kept["awaited"] = None
                if now[0] not in (working, roles.attention, self._review):  # no stop of these lanes waits for usage
                    self._end_paused(name)
                if before and before[0] == roles.attention and (spent := derivation.answer_key(agent)) is not None:
                    kept["spent_answer"] = spent
                elif now[0] == roles.attention and derivation.answer_key(agent) is None:
                    kept["spent_answer"] = None  # a new ask may be answered in the words of the last
                kept["parked_out"] = (
                    True
                    if before and now[0] == roles.waiting and before[0] in (self._review, roles.attention)
                    else None
                )  # a park out of Review or Needs attention: its release resumes the work, not the pull request
                kept["reviewed"] = (
                    self._heads(agent) if watches_field(self._waits.get(now[0], {}), "resumed_phase") else None
                )
                self._memory.keep(name, **kept)
            if before is None or (before[0], before[3]) != (now[0], now[3]):
                events += self._dependency_touched(self._dependents(name), name)
            if before is not None and lane and now[0] == self._feed.roles.done:
                self.queued(name, lambda: self._wake_citing(name))  # it reads every Needs attention task
            if lane and now[0] == self._feed.roles.waiting:
                self.block_waiting([name])
            self.touch(events, observed)
            return "unsettled" if unsettled else "derived"

    def _count_write(self: TaskActor, entry: Entry) -> None:
        """Count one write of a task record (a `task:changes` entry) with what the record change that read the row
        version it made led to: the earliest change at or past that version, which may follow the entry; a task the
        Board no longer holds open has no change to come, so its write counts `unmatched`."""
        written = entry.fields
        name = self._feed.current_id(written["task"])
        version = written.get("version", 0)
        if paired := next((outcome for seen, outcome in self._outcomes.get(name, ((), []))[0] if seen >= version), ""):
            self._count(name, written, paired)
        elif name in self._open.seen or self._feed.is_open(name):
            self._outcomes.setdefault(name, (deque(maxlen=_PAIRED), []))[1].append(written)
        else:
            self._count(name, written, "unmatched")

    def _count(self: TaskActor, name: str, written: Mapping[str, Any], outcome: str) -> None:
        lane = self._open.seen.get(name, ("",))[0]
        fields = ",".join(written.get("fields", ()))
        self.metrics.changes.labels(lane, written.get("writer", ""), fields, outcome).inc()

    def _quiet(self: TaskActor, name: str, agent: dict[str, Any], remembered: bool) -> bool:
        """Whether a record change leaves everything `_changed` compares as it was, read without the lock so the
        changes nothing waits on never queue behind it (an echo of the actor's own memory write is one)."""
        commented = not remembered and any(
            reads_field(fact, *_COMMENTED) for fact in self._waits.get(agent["state"], {})
        )
        if self._open.seen.get(name) != self._viewed(agent) or commented:
            return False
        held = self._memory.of(name).get("lint_held")
        if held is not None and held != digest(_lint_record(agent)):
            return False
        if agent["state"] in self._timed_lanes and tuple(start_criteria.expect_dates(agent["start_criteria"])) != (
            self._open.dates.get(name, ())
        ):
            return False
        return self._watched(name, *self._waited_on(agent))

    def _wake_citing(self: TaskActor, name: str) -> None:
        """Wake the holder of each Needs attention task whose reason names `name`, which just reached Done: the blocker
        it names may be fixed, so the holder re-checks it, then resumes or re-parks with a current reason. It reads
        without the lock, so no merge webhook waits on it."""
        cited = re.compile(rf"(?i)(?<![\w-]){re.escape(name)}(?!\d)")
        attention = self._feed.roles.attention
        for other in [other for other, (lane, *_) in tuple(self._open.seen.items()) if lane == attention]:
            agent = self._feed.task(other, lean=True)
            if not (agent and cited.search(derivation.question(agent))):
                continue
            why = (
                f"{name} is Done and the Needs attention reason names it: re-check that blocker, then resume or re-park"
            )
            if not self._tell(other, "blocker_done", why, "FEEDBACK"):
                logger.warning("task actor: the log refused the re-check wake of %s: its holder was not told", other)

    def _moved(self: TaskActor, data: dict[str, Any]) -> None:
        if not self._listens(data["id"], data.get("machine")):
            sieve.count("machine", "unlistened", sieve.DROPPED)
            return
        sieve.count("machine", "unlistened", sieve.KEPT)
        with self._lock, self._feed.pinned_rows():
            self._exit_phase(data["id"])
            name = data["id"]
            if self._memory.has(name, "awaited") or name in self._unread_settles:  # its wait may be over
                if self._feed.task(name, lean=True) is not None:  # still unreadable: a later event derives it
                    held = self._unread_settles.pop(name, None)
                    if held is not None and self._memory.of(name).get("session_event") != held:
                        self._memory.keep(name, session_event=held)
                self._touch_awaited(name)
            self._settle_busy(data)
            agent = self._feed.task(data["id"], lean=True)
            if agent and self._proof_awaited(agent, data.get("machine")):
                self._unsettle([name])  # its event is no digest fact
                self.touch([TaskTouched(name, Trigger.ON_SUBSTATE_CHANGE, "criteria")])
            elif agent and (fact := self._raised_fact(agent["state"], data.get("machine"))):
                self.touch([TaskTouched(data["id"], Trigger.ON_SUBSTATE_CHANGE, fact)])

    def _proof_awaited(self: TaskActor, agent: dict[str, Any], machine: str | None) -> bool:
        """Whether an event of `machine` may prove the work of `agent`: it meets an open criterion, or it is a pull
        request's on an open task held from Done until its merge."""
        if criteria.awaits(agent, machine, self._feed.render_approval):
            return True
        roles = self._feed.roles
        return (
            machine == criteria.PULLS and agent["state"] not in (roles.done, roles.final) and self._awaits_merge(agent)
        )

    def _raised_fact(self: TaskActor, state: str, machine: str | None) -> str | None:
        """The field of `state`'s rules a move of `machine` can raise: a delivery run's push or end releases a held
        `ready_pulls`, and its end a held `finished_merge` or `finished_unmerged`."""
        waits = self._waits.get(state, {})
        if watches_field(waits, "resumed_phase"):
            return "resumed_phase"
        if machine != self._feed.delivery_phase:
            return None
        fields = ("ready_pulls", "finished_merge", "finished_unmerged")
        return next((field for field in fields if watches_field(waits, field)), None)

    def _listens(self: TaskActor, name: str, machine: str | None) -> bool:
        """Whether a move of one of `name`'s machines can change anything the actor holds, read without the lock so the
        moves nothing waits on never queue behind it: a wait on an event it ends, a busy hold it settles, a lane whose
        fact it raises, a criterion it can meet, or a phase exit it owes."""
        memory = self._memory.of(name)
        if "awaited" in memory or "busy" in memory or name in self._unread_settles:
            return True
        with self._feed.pinned_rows():
            agent = self._feed.task(name, lean=True)
            if agent and self._proof_awaited(agent, machine):
                return True
            return bool(agent and self._raised_fact(agent["state"], machine)) or self._exit_owed(name, memory, agent)

    def _unsettle(self: TaskActor, names: Iterable[str]) -> None:
        """Drop the tasks' settled digests, so the next touch derives each."""
        for name in names:
            self._derived.pop(name, None)

    def _forget(self: TaskActor, name: str) -> None:
        self._derived.pop(name, None)
        for url in self._open.seen.pop(name, ("", (), (), ()))[2]:
            self._open.by_pr.get(url, set()).discard(name)
        self._exit_refused.pop(name, None)
        self._unread_settles.pop(name, None)
        self._start_failures.pop(name, None)
        self._deadlines.cancel(name)
        self._deadlines.cancel(_STARTED + name)
        self._deadlines.cancel(_RETRY + name)
        self._retries.owed.pop(name, None)
        self._end_paused(name)
        self._end_unmade(name, gone=True)  # no retry or restart is left to start it
        self._open.dates.pop(name, None)
        self._open.memories.pop(name, None)
        self._unwatch(name)

    def _dependents(self: TaskActor, name: str) -> set[str]:
        return {
            other
            for other, (_, dependencies, *_, fixes, _) in self._open.seen.items()
            if name in map(self._feed.current_id, (*dependencies, *fixes))
        }

    def _adopt(self: TaskActor, waits: Mapping[str, Mapping[str, str]]) -> None:
        """Derive on `waits` from here on."""
        self._waits = waits
        #: The lanes that wait on the service level expectation.
        self._timed_lanes = _reading(waits, "past_deadline")
        #: The lanes that wait on their tasks' dependencies, whose derivation flags a wait nothing ends. A rule that
        #: also waits for a dependency to finish resumes a parked task, so it waits on none.
        self._sweep_lanes = {
            lane
            for lane, facts in waits.items()
            if any(reads_field(fact, "unblocked") and not reads_field(fact, "dependency_finished") for fact in facts)
        }
        #: The lanes that wait on a task's Start Criteria.
        self._gated_lanes = _reading(waits, "heard_waits")

    def _reread_watches(self: TaskActor, *, moved: bool = False) -> None:
        """Take the watches a policy write left, and keep every open task to derive on them: none when unchanged,
        unless the Board machine `moved` to another version under them.

        Every settled digest goes with the old watches, so the next touch of a task derives it."""
        if isinstance(self._watches, Watches):
            self._watches.reread()
        waits = {lane: dict(facts) for lane, facts in self._watches.items()}
        held, self._holds = self._holds, getattr(self._watches, "holds", ())
        if waits == self._waits and held == self._holds and not moved:
            return
        self._adopt(waits)
        self._rewatch.update(self._open.seen)
        self._unsettle(list(self._derived))

    def policy_written(self: TaskActor) -> None:
        """Derive again, after a policy write, every open task when the watches changed, else the tasks whose move the
        board refused, as the write may have dropped the rule that did; the server calls it once the board judges by the
        rules the write left."""
        with self._pressing(), self._lock:
            exits = list(self._exit_refused)
            self._exit_refused.clear()
            for name in exits:
                self._exit_phase(name)
            self._reread_watches()
            self._rederive(self._holding("move_refused").difference(self._rewatch))
        for name in sorted(self._rewatch):  # the whole board, so one hold of the lock each
            self._yield()
            with self._lock:
                if agent := self._feed.task(name, lean=True):
                    self._watch(name, agent)
                    self._rederive([name])
                self._rewatch.discard(name)  # only once installed, so a raise leaves it for the retry

    def _rederive(self: TaskActor, names: Collection[str]) -> None:
        for name in names:
            self._memory.keep(
                name, tries=None
            )  # a move is not sent twice on the same facts, and only the policy changed
        self.touch(TaskTouched(name, Trigger.ON_POLICY_REVISED, "policy written") for name in names)

    @staticmethod
    def _dependency_touched(names: Iterable[str], cause: str) -> list[TaskTouched]:
        return [TaskTouched(name, Trigger.ON_SUBSTATE_CHANGE, cause) for name in names]
