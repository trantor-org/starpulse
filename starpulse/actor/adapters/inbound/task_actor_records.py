"""What a change of a task's record or of the board's watches touches in the actor's indexes."""

import re
from collections.abc import Collection, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor_shared import _LAUNCH, _RETRY, _STARTED, _lint_record, _view, logger
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.board.model import criteria
from starpulse.board.model.bindings import Watches

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

#: The facts a comment or a description write alone raises, which the view does not show.
_COMMENTED = frozenset(
    (
        "answer_recorded",
        "operator_pushback",
        "pr_closed_unmerged_complete",
        "wait_requested",
        "ask_requested",
        "archive_requested",
        "landed_requested",
        "move_requested",
        "freeze_requested",
        "unfreeze_requested",
    )
)


class RecordsMixin:
    def _init_records(self) -> None:
        self._journaled: dict[str, str] = {}

    def _index(self: TaskActor, agent: dict[str, Any], memory: Mapping[str, Any] | None = None) -> None:
        """Take `agent`'s lane, dependencies, pull requests and checked criteria into the indexes; `memory` is its memory
        when the caller read it with the rest, else it is read here."""
        name = agent["id"]
        for url in self._seen.get(name, ("", (), (), ()))[2]:
            self._by_pr.get(url, set()).discard(name)
        self._seen[name] = _view(agent)
        memory = self._memory.of(name) if memory is None else memory
        if "start_ask" in memory:
            self._start_asked.add(name)
        if "pin_held" in memory:  # the merge of a pin bump, which no held task cites, derives each of these
            self._pin_held.add(name)
        if "lint_held" in memory:  # so an edit that repairs the record is still seen to change it
            self._lint_held[name] = _lint_record(agent)
        left = memory.get("lane_entered", [""])[0]
        if left != agent["state"]:
            if left:  # a task the actor first meets has no entry it saw: a restart re-reads each one
                self._end_entered(name, agent["state"])
            entered = agent.get("entered") or 0.0
            kept: dict[str, Any] = {"lane_entered": [agent["state"], entered], "left": left}
            roles = self._feed.roles
            if left == roles.working:  # its nudges and resumes are counted afresh at the next visit
                kept.update(resumes=None, restarted=None, revive=None, nudged=None)
            # an answer out of Needs attention is no new delivery: work merged while parked stays shipped
            if agent["state"] == roles.working and left != roles.attention:
                kept["work_floor"] = entered
                kept["floor_summary"] = (agent.get("final_summary") or "").strip()
            elif agent["state"] not in (roles.working, roles.attention):
                kept["work_floor"] = kept["floor_summary"] = None
            self._memory.keep(name, restart=None, **kept)  # a restart wanted in one stay In Progress is not the next's
        self._watch(name, agent)
        for url in agent.get("prs", ()):
            self._by_pr.setdefault(url, set()).add(name)

    def _changed(self: TaskActor, data: dict[str, Any]) -> None:
        """Re-derive what a change of one task's record touches: the task itself when its lane, dependencies, pull
        requests or checked criteria changed, and the tasks depending on it when its lane or checked criteria did: a
        dependency stays open for criteria its dependent may not need."""
        observed = self._clock()
        name, agent = data["id"], data["agent"]
        with self._lock:
            before = self._seen.get(name)
            if agent is None:  # merged or gone: the tasks that waited on it may now proceed
                self._forget(name)
                self.touch(self._dependency_touched(self._dependents(name), name), observed)
                return
            if name in self._branches_unheld:
                self._branches_unheld.discard(name)
                self._link_branches()  # the record lands the link, which derives the task
            regated = self._watch(name, agent)
            repaired = name in self._lint_held and self._lint_held[name] != _lint_record(agent)
            if repaired:
                del self._lint_held[name]
                self._refused.pop(name, None)
                self._memory.keep(name, lint_held=None)
            rearmed = agent["state"] in self._timed_lanes and tuple(
                criteria.expect_dates(agent["start_criteria"])
            ) != self._dates.get(name, ())
            waits = self._waits.get(agent["state"], {})
            pushable = bool(_COMMENTED.intersection(waits))  # a comment leaves the view as it was
            if before == (now := _view(agent)) and not (repaired or rearmed or regated or pushable):
                return
            if before == now and (pushable or regated):
                # a comment or a changed gate is no digest fact: a settled Waiting task derives again to read it
                self._unsettle([name])
            self._index(agent)
            lane = before is None or before[0] != now[0]
            if now[0] != self._feed.roles.working:
                self._released_visit.discard(name)
            events = [TaskTouched(name, Trigger.ON_ENTRY, now[0])] if lane else []
            if before is not None and lane:
                events.append(TaskTouched(name, Trigger.ON_EXIT, before[0]))
            if not lane:
                events.append(TaskTouched(name, Trigger.ON_SUBSTATE_CHANGE, "record"))
            if before is None or before[0] != now[0]:
                self._tried.pop(name, None)
                self._unready_logged.pop(name, None)
                working = self._feed.roles.working
                # the launch, revive or release resume of a move in waits for room across the record change telling of it
                verb = self._waiting_verb(name)
                owed = verb in (_LAUNCH, "revive") or self._memory.has(name, "release_due")
                # the scheduler may read a task's move into Ready before this actor does: that move keeps its pick
                if not (now[0] == working and owed) and not self._picked_in(name, now[0]):
                    self._stop_waiting(name, verb)  # a start kept since that read is its sender's
                if before is not None and before[0] == working:
                    self.capacity_changed()  # the task left In Progress: its slot is free
                kept: dict[str, Any] = {} if now[0] == working else {"busy": None, "resumes": None, "revive": None}
                roles = self._feed.roles
                if before and before[0] == roles.attention and (spent := derivation.answer_key(agent)) is not None:
                    kept["spent_answer"] = spent
                elif now[0] == roles.attention and derivation.answer_key(agent) is None:
                    kept["spent_answer"] = None  # a new ask may be answered in the words of the last
                kept["parked_out"] = (
                    True
                    if before and now[0] == roles.waiting and before[0] in (self._review, roles.attention)
                    else None
                )  # a park out of Review or Needs attention: its release resumes the work, not the pull request
                kept["reviewed"] = self._heads(agent) if "phase_resumed" in self._waits.get(now[0], {}) else None
                self._memory.keep(name, **kept)
            if before is None or (before[0], before[3]) != (now[0], now[3]):
                events += self._dependency_touched(self._dependents(name), name)
            if before is not None and lane and now[0] == self._feed.roles.done:
                self._wake_citing(name)
            self.touch(events, observed)

    def _wake_citing(self: TaskActor, name: str) -> None:
        """Wake the holder of each Needs attention task whose reason names `name`, which just reached Done: the blocker
        it names may be fixed, so the holder re-checks it, then resumes or re-parks with a current reason."""
        cited = re.compile(rf"(?i)(?<![\w-]){re.escape(name)}(?!\d)")
        attention = self._feed.roles.attention
        for other in [other for other, (lane, *_) in self._seen.items() if lane == attention]:
            agent = self._feed.task(other, lean=True)
            if not (agent and cited.search(derivation.question(agent))):
                continue
            why = (
                f"{name} is Done and the Needs attention reason names it: re-check that blocker, then resume or re-park"
            )
            if not self._wake_holder(other, "FEEDBACK", why):
                logger.warning("task actor: the log refused the re-check wake of %s: its holder was not told", other)

    def _moved(self: TaskActor, data: dict[str, Any]) -> None:
        with self._lock, self._feed.pinned_rows():
            self._exit_phase(data["id"])
            if self._memory.has(data["id"], "awaited") or data["id"] in self._unread_settles:  # its wait may be over
                if self._feed.task(data["id"], lean=True) is not None:  # still unreadable: a later event derives it
                    self._unread_settles.discard(data["id"])
                self._touch_awaited(data["id"])
            self._settle_busy(data)
            agent = self._feed.task(data["id"], lean=True)
            if agent and "phase_resumed" in self._waits.get(agent["state"], {}):
                self.touch([TaskTouched(data["id"], Trigger.ON_SUBSTATE_CHANGE, "phase_resumed")])

    def _unsettle(self: TaskActor, names: Iterable[str]) -> None:
        """Drop the tasks' settled digests, so the next touch derives each."""
        for name in names:
            self._derived.pop(name, None)

    def _forget(self: TaskActor, name: str) -> None:
        self._derived.pop(name, None)
        for url in self._seen.pop(name, ("", (), (), ()))[2]:
            self._by_pr.get(url, set()).discard(name)
        self._tried.pop(name, None)
        self._turns_open.discard(name)
        self._lint_held.pop(name, None)
        self._refused.pop(name, None)
        self._refused_moves.discard(name)
        self._exit_refused.pop(name, None)
        self._released_visit.discard(name)
        self._entered_end.pop(name, None)
        self._unready_logged.pop(name, None)
        self._deadlines.cancel(name)
        self._deadlines.cancel(_STARTED + name)
        self._deadlines.cancel(_RETRY + name)
        self._retrying.pop(name, None)
        self._dates.pop(name, None)
        for each in (
            self._sessions,
            self._booted,
            self._lost_answered,
            self._unpinned,
            self._settle_answered,
            self._journaled,
            self._start_failures,
        ):
            each.pop(name, None)
        self._unread_settles.discard(name)
        for key in [key for key in self._session_sent if key[0] == name]:
            del self._session_sent[key]
        self._unwatch(name)

    def _dependents(self: TaskActor, name: str) -> set[str]:
        return {
            other
            for other, (_, dependencies, *_) in self._seen.items()
            if name in map(self._feed.current_id, dependencies)
        }

    def _adopt(self: TaskActor, waits: Mapping[str, Mapping[str, str]]) -> None:
        """Derive on `waits` from here on."""
        self._waits = waits
        #: The lanes that wait on the service level expectation.
        self._timed_lanes = {lane for lane, facts in waits.items() if "overdue" in facts}
        #: The lanes that wait on their tasks' dependencies, whose derivation flags a wait nothing ends.
        self._sweep_lanes = {lane for lane, facts in waits.items() if "deps_done" in facts}
        #: The lanes that wait on a task's Start Criteria.
        self._gated_lanes = {lane for lane, facts in waits.items() if "criteria_met" in facts}

    def _reread_watches(self: TaskActor) -> None:
        """Take the watches a policy write left, and keep every open task to derive on them: none when unchanged.

        Every settled digest goes with the old watches, so the next touch of a task derives it."""
        if isinstance(self._watches, Watches):
            self._watches.reread()
        waits = dict(self._watches)
        if repr(waits) == repr(self._waits):  # a reorder changes which fact wins, which `==` would not see
            return
        self._adopt(waits)
        self._rewatch.update(self._seen)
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
            self._rederive(set(self._refused_moves).difference(self._rewatch))
        for name in sorted(self._rewatch):  # the whole board, so one hold of the lock each
            self._yield()
            with self._lock:
                if agent := self._feed.task(name, lean=True):
                    self._watch(name, agent)
                    self._rederive([name])
                self._rewatch.discard(name)  # only once installed, so a raise leaves it for the retry

    def _rederive(self: TaskActor, names: Collection[str]) -> None:
        for name in names:
            self._tried.pop(name, None)  # a move is not sent twice on the same facts, and only the policy changed
        self.touch(TaskTouched(name, Trigger.ON_POLICY_REVISED, "policy written") for name in names)

    @staticmethod
    def _dependency_touched(names: Iterable[str], cause: str) -> list[TaskTouched]:
        return [TaskTouched(name, Trigger.ON_SUBSTATE_CHANGE, cause) for name in names]
