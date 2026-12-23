"""Touching a task: derive what its lane waits on and write the first move that holds."""

import hashlib
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound import task_actor_shared as shared
from starpulse.actor.adapters.inbound.task_actor_shared import (
    _FREEZE_ZONE,
    _STARTED,
    CATCHING,
    PASS,
    Pass,
    _lint_record,
    _view,
    is_unsettled,
    logger,
    note_unsettled,
)
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.actor.model.derivation import FACTS
from starpulse.actor.model.effects import REQUEST_START, effects_of
from starpulse.board.model import start_criteria
from starpulse.board.model.claims import freezer_session, unfreeze_refusal
from starpulse.board.model.writes import FLAGGED, OPERATOR, settling
from starpulse.event_log import start_requests

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
    from starpulse.contracts.operator_ask import OperatorAsk

lazy from starpulse.contracts import operator_ask

#: The touch causes that name a source; any other cause names a task or a subject, so its trigger is the source.
_TOUCH_SOURCES = frozenset(
    {
        "record",
        "holds read",
        "deadline",
        "phase_resumed",
        "pull requests projected",
        "pull request store saved",
        "merge webhook",
        "main checks run",
        "session settled",
    }
)
#: The facts whose write moves a task because its pull requests ended; the merge-to-move histogram observes them.
_MERGE_FACTS = frozenset({"pr_terminal", "pr_merged", "pr_merged_unfinished"})
#: The facts whose event parks a task in Needs attention on an ask of their own, which their fact holds typed.
_ASKS = (
    "overdue",
    "pr_failing",
    "pr_closed_unmerged",
    "pr_merged_unfinished",
)
#: The facts that park a task whose holder or start failed, on an ask typed likewise that an earlier answer never settles.
_FAILURE_ASKS = ("start_failed", "session_lost_spent")
#: The only facts a frozen task's lane waits on: the requests to freeze or lift the freeze.
_FREEZES = ("freeze_requested", "unfreeze_requested")
#: The requests that end a task, which outrank every other wait.
_REQUESTED_ENDS = ("archive_requested", "close_requested")
#: The waits whose one event leads to In Progress for a task a session was dispatched to, else to Ready.
_RESUMES = frozenset({"deps_done", "criteria_met"})
#: The session facts whose row keeps the task's lane and carries out an effect.
_SESSION_STAYS = frozenset({"session_ended", "session_pinned", "session_open", "session_lost", "settled_idle"})
#: The facts that park a task whose start failed.
_START_FACTS = frozenset({"start_failed", "start_failed_board"})
#: The facts whose move into In Progress releases nothing: the operator's own word, the task's session resuming a phase,
#: or a not-green pull request.
_OWN_ENTRIES = frozenset({"operator_pushback", "move_requested", "phase_resumed"})


class DeriveMixin:
    def _init_derive(self, started: Callable[[str], bool], deployed: str) -> None:
        #: The event subject of the next StarPulse deploy, which a task whose session start failed on a board fault waits
        #: on in Waiting; empty parks that task in Needs attention.
        self._deployed = deployed
        #: The session whose dispatch to a task is mid-write, so its retry runs only while that session still holds it.
        #: Whether a session was ever dispatched to a task, given its id, which the start event answers.
        self._started = started

    def _digest(self: TaskActor, agent: dict[str, Any]) -> str:
        """A digest of every fact a derivation of the task reads: its record, its dependencies' lanes and checked
        criteria, the state of each pull request it cites, and whether its deadline has passed."""
        name = agent["id"]
        dependencies = []
        for dependency in agent["dependencies"]:
            other = self._feed.task(dependency, lean=True)
            dependencies.append((dependency, self._cleared(dependency), other and _view(other)))
        pulls = [(url, self._pull_state(url)) for url in agent["prs"]]
        timed = agent["state"] in self._timed_lanes
        deadline = derivation.deadline(self._port, agent) if timed else None
        facts = (
            name,
            _view(agent),
            _lint_record(agent),
            agent.get("type"),
            dependencies,
            pulls,
            agent.get("entered") if timed else None,
            bool(deadline and deadline[0] <= self._wall()),
            sorted(self._watching.heard.get(name, ())),
            self._session_of(name),
        )
        return hashlib.sha1(repr(facts).encode(), usedforsecurity=False).hexdigest()[:16]

    def touch(self: TaskActor, events: Iterable[TaskTouched], observed: float | None = None) -> set[str]:
        """The one entry every trigger source derives through, under the lock: derive each task touched once, in name
        order but those a webhook touched citing a merged pull request first, as their move is the one a merge waits
        for. Say which tasks moved to another lane."""
        events = list(events)
        observed = self._clock() if observed is None else observed
        webhook = {each.task for each in events if each.trigger == Trigger.ON_WEBHOOK}

        def merged(name: str) -> bool:
            urls = self._open.seen[name][2] if name in webhook and name in self._open.seen else ()
            return any((record := self._record(url)) and record["state"] == "MERGED" for url in urls)

        names = sorted({each.task for each in events}, key=lambda name: (not merged(name), name))
        for each in events:
            lane = self._open.seen.get(each.task, ("",))[0]
            self.metrics.touches.labels(lane, each.cause if each.cause in _TOUCH_SOURCES else each.trigger.value).inc()
        with self._feed.pinned_rows(names):  # one read of every row the pass starts on
            return {name for name in names if not self._waiting_unchanged(name) and self._derive(name, observed)}

    def _waiting_unchanged(self: TaskActor, name: str) -> bool:
        """Whether a Waiting task's facts digest to what it was last derived on, so touching it again has nothing to
        derive; its deadline is armed again, as a derivation would."""
        if self._open.seen.get(name, ("",))[0] != self._feed.roles.waiting:
            return False
        agent = self._feed.task(name, lean=True)
        if agent is None or self._derived.get(name) != self._digest(agent):
            return False
        self._arm(name, agent)
        return True

    @staticmethod
    def _webhooks(names: Iterable[str], cause: str) -> list[TaskTouched]:
        return [TaskTouched(name, Trigger.ON_WEBHOOK, cause) for name in names]

    def _derive(self: TaskActor, name: str, observed: float) -> bool:
        """Derive the task's waits, time the derivation, and note the facts it settled on. Say whether
        it moved the task to another lane."""
        self._feed.repin()
        agent = self._feed.task(name, lean=True)
        if agent is None:
            return self._reopen_completed(name, observed)
        if self._open.seen.get(name, ("",))[0] != agent["state"]:  # a task unseen is one reopened out of the archive
            if name not in CATCHING.get():  # a feed still behind after the catch-up re-derives on its next event
                token = CATCHING.set(CATCHING.get() | {name})
                try:
                    self._changed(
                        {"id": name, "agent": agent}
                    )  # its change event, still queued behind the lock's other work
                    if self._open.seen.get(name, ("",))[0] == agent["state"]:
                        return self._derive(name, observed)  # indexed now: this touch is still owed its derive
                finally:
                    CATCHING.reset(token)
            return False
        passing = PASS.set(this := Pass())  # from here the pass reads the task's record once
        try:
            digest = self._digest(agent)
            if (fault := self._memory.of(name).get("fault")) and fault[0] != agent["state"]:
                self._memory.keep(
                    name, fault=None
                )  # the task left the faulted lane: a fault met again on its return is written again
            started = self._clock()
            try:
                with (
                    self._memory.batched()
                ):  # the facts' holds merge: one that undoes another's leaves nothing to write
                    moved = self._derive_waits(name, agent, observed, digest)
                    # a frozen task's holds are not read, so the one it was frozen under stands
                    if not (this.held or agent.get("frozen")) and self._memory.has(name, "hold"):
                        self._memory.keep(name, refused=None, hold=None)
                    if not moved:
                        self._owner_ready(agent)
            except Exception as error:
                moved = self._fault(agent, "derive", error)
            finally:
                self._timed_derive(agent["state"], this.hooked, self._clock() - started)
            self._feed.repin()
            kept = self._memory.of(name)
            if this.unsettled or "pin_held" in kept or "move_refused" in kept:
                self._derived.pop(name, None)  # its hold, failure or refusal can end with no fact of the task changing
            else:
                self._derived[name] = digest
            return moved
        finally:
            PASS.reset(passing)

    def _reopen_completed(self: TaskActor, name: str, observed: float) -> bool:
        # a completed Done task is archived, so `feed.task` leaves it out: `held` alone reaches its move request
        agent = self._feed.held(name, lean=True)
        if agent is None or getattr(self._request(agent), "kind", "") != "move":
            return False
        return self._derive_waits(name, agent, observed, self._digest(agent))

    def _derive_waits(self: TaskActor, name: str, agent: dict[str, Any], observed: float, digest: str) -> bool:
        """Write the first move the task's lane waits on whose fact holds, and say whether one was written. A move already
        tried on these facts (`digest`), or one the board refuses, leaves the next fact its turn: a Waiting task whose
        return to Review is refused still reaches Ready, and a move skipped is tried again once the facts digest changes. A
        transient refusal ends the pass instead: its facts are stale, so a later fact (a closed pull request's ask) must
        not win over the change that raced it (an archive request)."""
        self.metrics.derivations[name] += 1
        self._arm(name, agent)
        frozen = agent.get("frozen")
        if agent["state"] in self._sweep_lanes and not frozen and (reasons := self._stuck(agent)):
            self._note_hold(agent, reasons, FLAGGED)
        waits = self._waits.get(agent["state"], {})
        if frozen:  # a frozen task keeps its lane: only a request to freeze it again or to lift the freeze is read
            waits = {fact: event for fact, event in waits.items() if fact in _FREEZES or fact in _SESSION_STAYS}
        # An archive or close request outranks every release: a dependent stripped of an archived dependency still
        # archives. An end's lease row runs before the loss rows, whatever the declared order: it is what knows a restart's stop.
        waits = dict(
            sorted(waits.items(), key=lambda wait: (wait[0] not in _REQUESTED_ENDS, wait[0] != "session_ended"))
        )
        if "overdue" in waits and (released := self._drop_ended_waits(agent, digest)) is not None:
            return released  # a dead wait is released at detection, before any release it would block
        if "archive_requested" in waits and (dropped := derivation.archive_dropped(self._port, agent)):
            self._answer_request(agent, dropped, digest)
        if "landed_requested" in waits and (refused := derivation.landed_refused(self._port, agent)):
            self._answer_request(agent, refused, digest)
        for fact, event in waits.items():
            target = self._moves.get((agent["state"], event))
            if fact in _RESUMES:  # started work resumes where it was; the rest is picked up again
                roles = self._feed.roles
                target = self._moves.get(
                    (agent["state"], f"{event}:{roles.working if self._started(name) else roles.ready}")
                )
            ask: OperatorAsk | None = None
            try:
                held = FACTS.get(fact, lambda *_: None)(self._port, agent)
                if held is not None and fact in (*_ASKS, *_FAILURE_ASKS):
                    ask = held[1]
                    if fact in _ASKS and derivation.answer_to(agent, ask) is not None:
                        continue
                    held = (held[0], operator_ask.render(ask))
                elif held is not None and fact == "ask_requested":
                    self._feed.repin()  # the request is read past the pass's rows: reread the ask its park stored with it
                    parked = self._feed.task(name, lean=True) or agent
                    asked = derivation.asked_as(parked, held[1])
                    if any(each["met"] for each in asked):
                        continue
                    ask = next((each["ask"] for each in asked if isinstance(each["ask"], dict)), parked.get("ask"))
                elif held is not None and fact == "deps_done_asked":
                    ask = agent.get("ask")
            except Exception as error:
                return self._fault(agent, f"fact {fact}", error)
            if held is None:
                continue
            idle = (fact in ("deps_unresolved", "criteria_checked") and derivation.no_progress_ask(agent)) or (
                fact == "pr_merged" and derivation.cleared_merge(self._port, agent)
            )
            if (
                fact == "deps_unresolved"
                and target
                and self._feed.roles.outranks(agent["state"], target)
                and derivation.unanswered(agent)
                and not idle
            ):
                continue  # the lane outranks the one the dependency leads to and its question is pending: a park drops the question
            evidence, comment = held
            if fact in _SESSION_STAYS:  # a session row that keeps the lane carries its effect out and the pass goes on
                self._session_row(fact, agent, evidence)
                continue
            if fact == "move_requested":
                event = f"{event}:{derivation.requested_lane(self._port, agent)}"  # the edge's own id, in the lookup and the History
                target = self._moves.get((agent["state"], event))
            if target is None or (self._is_closed(target) and event != "ARCHIVE"):
                return self._fault(agent, f"move {event}", self._no_move(agent["state"], event, target))
            if not idle and self._bars(name, agent["state"], target, event):
                continue  # a parked question not yet answered outranks the wait: its answer derives the task again
            released = target == self._feed.roles.working and agent["state"] == self._feed.roles.waiting
            reserved = released and fact not in _OWN_ENTRIES  # only this pass's own reservation is its to give back
            if reserved and not self._session_live(name) and not self._room(name, "resume", reserve=True):
                logger.info("task actor: %s is released and stays in Waiting for room for its session", name)
                note_unsettled()  # `capacity_changed` derives it again once room frees
                return False
            if reserved:
                self._memory.keep(name, admitted=True)  # its slot is reserved: `_release` asks for none
            mid_turn = self._memory.has(name, "turn_open") and not self._memory.has(name, "stuck")
            if target == self._feed.roles.attention and fact != "move_requested" and mid_turn:
                continue  # the operator is asked once the holder's turn ends
            if fact == "pr_ready" and target == agent["state"]:
                continue  # the enqueue holds no lane and writes nothing: later rows run, and keep their tried mark
            sent = (agent["state"], event, evidence, digest)
            if self._was_tried(name, sent):
                if reserved:
                    self._unreserve(name)
                continue
            self._try(name, sent)
            changes = derivation.stale(self._port, agent) if fact.startswith("deps_done") else {}
            if fact == "criteria_met":
                changes = {"startCriteria": start_criteria.released(agent["start_criteria"])}
            answered = fact == "deps_unresolved" and agent.get("ask") and not derivation.unanswered(agent)
            if (
                idle or answered
            ):  # an answered question, or the actor's own that a wait, finish or cleared merge replaces, goes
                changes = {"ask": None}
            if fact == "deps_unresolved" and agent["dependencies"] and not derivation.unmet(self._port, agent):
                # parked on criteria: no listed dependency holds the task, and one would be a second release gate
                changes |= {"dependencies": [], "dependencyNeeds": []}
            if fact == "start_failed_board":
                # one release gate: a dependency that still holds the task gates the park by itself, and one that no
                # longer does is dropped, or it would release the task at once into the same fault
                event_ = {"id": self._deployed, "kind": "event", "subject": self._deployed}
                held_by = derivation.unmet(self._port, agent)
                spent = start_criteria.spent(
                    agent["start_criteria"]
                )  # its start met these, or each releases it at once
                changes = {"startCriteria": []} if held_by else {"startCriteria": [event_, *spent], "dependencies": []}
            dispatch = evidence if fact == "session_dispatched" else None  # (session, answered, at)
            if dispatch:
                changes = {"assignee": dispatch[0]}
                self._deadlines.arm(_STARTED + name, self._wall() + shared._START_BOUND_S)
            if target == agent["state"]:  # a stay: a ready pull request is enqueued, any other fact holds the lane
                if reserved:
                    self._unreserve(name)
                if fact in _FREEZES:
                    self._freeze(agent, fact)
                return False
            merge = derivation.latest_merge(self._port, agent) if fact in _MERGE_FACTS else None
            merged, record = merge or (None, None)
            effects = effects_of(self._feed.roles, agent["state"], fact, target)
            parked = (
                fact in ("wait_requested", "deps_unresolved")
                and agent["state"] == self._feed.roles.working
                and target == self._feed.roles.waiting
            )
            # kept before the move, which the reaper's signal can follow at once
            if parked and (wanted := self._request(agent)) is not None:
                self._memory.keep(name, parked_by=[wanted.by, self._wall()])
            if self._write(
                name,
                target,
                comment,
                observed,
                source=agent["state"],
                stale=changes,
                merged=merged,
                timed=self._merge_after_entry(agent, merged),
                received=self._store.merge_webhook_at(record["repo"], record["number"]) if record else None,
                effects=effects,
                start=REQUEST_START in effects and not agent["assignee"] and bool(agent["model"]),
                event=event,
                answer_refused=(lambda text, judged=evidence: self._answer_request(agent, text, digest, judged))
                if fact == "close_requested"
                else None,
                answer=evidence if fact == "answer_recorded" else "",
                session=dispatch[0]
                if dispatch
                else derivation.answer_session(agent)
                if fact == "answer_recorded"
                else "",
                dispatch=dispatch,
                parked=(
                    f"{name} {self._start_failures[name].what}: {evidence}"
                    if fact in _START_FACTS
                    else f"{name} lost its session with no progress"
                    if fact == "session_lost_spent"
                    else ""
                ),
                ask=ask if target == self._feed.roles.attention else None,
                lifts_ask=idle,
            ):
                if fact == "session_lost_spent":
                    self._memory.keep(name, resumes=None, lost=None, resume_held=None, unreachable=None)
                    if heard := self._session_of(name):
                        self._memory.keep(name, lost_answered=heard.seq)
                if fact in _START_FACTS:  # the start's failure is answered: the scheduler's record of it is taken back
                    failure = self._start_failures.pop(name, None)
                    if fact == "start_failed" and failure is not None and failure.unstarted:
                        self._keep_start_ask(name, comment)
                    if self._state is not None:
                        start_requests.forgive(self._state, name)
                if fact == "operator_pushback" and not self._wake_holder(name, "FEEDBACK", evidence):
                    logger.warning("task actor: the log refused the feedback wake of %s: its holder was not told", name)
                return True
            if parked:
                self._memory.keep(name, parked_by=None)
            if reserved:
                self._unreserve(name)
            if fact in _START_FACTS and is_unsettled():
                self._owe(name, "derive", lambda: self._derive_overdue(name))  # the refusal armed no retry: this does
            if not self._was_tried(name, sent):
                return False  # the file changed under a transient refusal: the next pass judges it anew, no later fact
        if agent["state"] == self._feed.roles.working:
            self._log_unready(agent)
        return False

    def _drop_ended_waits(self: TaskActor, agent: dict[str, Any], digest: str) -> bool | None:
        """Release a Waiting task from a wait that can never end or an incident's hold that has, with no ask: the
        dependency is dropped. None while every wait is live; else whether a release was written."""
        name = agent["id"]
        dead, spent = derivation.lost(self._port, agent), derivation.spent_holds(self._port, agent)
        if not (lost := {**dead, **spent}):
            return None
        sent = (agent["state"], "dead", tuple(lost), digest)
        if self._was_tried(name, sent):
            return False
        self._try(name, sent)
        kept = [dependency for dependency in agent["dependencies"] if dependency not in lost]
        written = self._apply(
            name,
            {"dependencies": kept},
            f"Dropped {'dead' if dead else 'finished'} dependency: {'; '.join(lost.values())}.",
        )
        if not written.ok:
            logger.warning("task actor: the dependency of %s was not dropped: %s", name, written.output)
            self._refused_by(written)
            if written.transient:
                note_unsettled()
                self._untry(name)  # tried again on the next derivation
        return written.ok

    def _answer_request(self: TaskActor, agent: dict[str, Any], text: str, digest: str, judged: str = "") -> None:
        """Answer a request the actor carries out nothing of (an archive a merged pull request dropped, a landed-elsewhere
        close that lands nothing) with one comment, once per request version and facts `digest`. With `judged`, the
        refused request's `kind:version`, a request made since is left pending."""
        name, asked = agent["id"], self._request(agent)
        if asked is None or (judged and f"{asked.kind}:{asked.version}" != judged):
            return
        sent = ("answered", text, digest, asked.version)
        if self._was_tried(name, sent):
            return
        self._try(name, sent)
        with settling(asked.version):
            written = self._apply(name, {}, text)
        if not written.ok:
            logger.warning("task actor: the request of %s was not answered: %s", name, written.output)
            if written.transient:
                note_unsettled()
                self._untry(name)
            else:
                self._refused_by(written)

    def _freeze(self: TaskActor, agent: dict[str, Any], fact: str) -> None:
        """Carry out a request to freeze the task or to lift its freeze, or answer it with one comment when the freeze or
        its requester forbids it. Freezing is open to the operator and to an agent on a task a session started; lifting it
        to the operator and the requester the freeze names."""
        name, frozen = agent["id"], agent.get("frozen") or {}
        freezing = fact == "freeze_requested"
        if (asked := self._request(agent)) is None:
            return
        who, reason = asked.by or "unknown", asked.reason
        changes: dict[str, Any] = {}
        if freezing and frozen:
            text = f"Freeze refused: {name} is already frozen by {frozen['by']}: {frozen['reason']}."
        elif freezing and who != OPERATOR and not self._port.started(name):
            text = (
                f"Freeze refused: {name} was never started, and a freeze is not an intake hold. Put a suggestion in the "
                "digest, or park a design question in Needs attention (`board_ask`)."
            )
        elif freezing:
            at = datetime.fromtimestamp(self._wall(), _FREEZE_ZONE).strftime("%Y-%m-%d %H:%M")
            changes = {"frozen": {"by": who, "at": at, "reason": reason}}
            text = f"Frozen by {who}: {reason}"
        elif not frozen:
            text = f"Unfreeze refused: {name} is not frozen."
        elif refusal := unfreeze_refusal(
            name, frozen, who, started=self._started(name), gone=self._session_gone(freezer_session(frozen))
        ):
            text = f"Unfreeze refused: {refusal}."
        else:
            changes = {"frozen": {}}
            text = f"Unfrozen by {who}: lifted the freeze by {frozen['by']}: {frozen['reason']}"
        with settling(asked.version):  # the freeze keeps the lane, so the answer is the request's own end
            written = self._apply(name, changes, text)
        if not written.ok:
            logger.warning("task actor: the %s of %s was not written: %s", fact, name, written.output)
            if written.transient:  # not a refusal: the next pass carries the request out
                note_unsettled()
                self._untry(name)
            else:
                self._refused_by(written)

    def _log_unready(self: TaskActor, agent: dict[str, Any]) -> None:
        """Log once per change the condition that keeps a working task's open pull request from being ready."""
        reasons = derivation.unready(self._port, agent)
        name = agent["id"]
        if reasons is None:
            self._memory.keep(name, unready=None)
            return
        if not self._newly(name, "unready", reasons):
            return
        logger.info("task actor: %s has a pull request that is not ready: %s", agent["id"], reasons)
