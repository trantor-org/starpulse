"""Touching a task: derive what its lane waits on and write the first move that holds."""

import hashlib
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, NamedTuple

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
#: The facts that park a task whose holder or start failed, on a stuck mark that an earlier answer never settles.
_FAILURE_ASKS = ("start_failed", "session_lost_spent")
#: The only requests a frozen task takes: to freeze it again or to lift the freeze.
_FREEZES = ("freeze_requested", "unfreeze_requested")
#: The rows that carry out a pending archive, close, landed-elsewhere, freeze or hand move, in the order they are read,
#: all before any lane is chosen: an archive or close outranks every release, so a dependent stripped of an archived
#: dependency still archives. A holder's own park and ask are lane rows, ranked among the other facts.
_REQUEST_ROWS = ("archive_requested", "close_requested", *_FREEZES, "landed_requested", "move_requested")
#: The waits whose one event leads to In Progress for a task a session was dispatched to, else to Ready.
_RESUMES = frozenset({"deps_done", "criteria_met"})
#: The session facts whose row keeps the task's lane and carries out an effect.
_SESSION_STAYS = frozenset({"session_ended", "session_pinned", "session_open", "session_lost", "settled_idle"})
#: The facts that park a task whose start failed.
_START_FACTS = frozenset({"start_failed", "start_failed_board"})
#: The facts whose move into In Progress releases nothing: the operator's own word, the task's session resuming a phase,
#: or a not-green pull request.
_OWN_ENTRIES = frozenset({"operator_pushback", "move_requested", "phase_resumed"})


class _Choice(Enum):
    """How a row ended the choice of a task's lane; a row that leaves the next its turn answers None."""

    MOVED = "moved"
    HELD = "held"  # the task keeps its lane: a freeze, a raced write or a fault
    ROOM = "room"  # a release waits for room for its session


def _choice(moved: bool) -> _Choice:
    return _Choice.MOVED if moved else _Choice.HELD


class _Row(NamedTuple):
    """A lane or request row that holds: its fact, the edge it fires and what the fact holds."""

    fact: str
    event: str
    target: str
    evidence: Any
    comment: str
    ask_fields: Mapping[str, Any]  # the `ask` or `stuck` mark a move into Needs attention stores
    idle: bool  # the move lifts an ask of the actor's own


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
        """Carry out or answer the task's pending request, else choose its lane, then look after its session whether or
        not it moved. Say whether the task moved."""
        self.metrics.derivations[name] += 1
        self._arm(name, agent)
        frozen = agent.get("frozen")
        if agent["state"] in self._sweep_lanes and not frozen and (reasons := self._stuck(agent)):
            self._note_hold(agent, reasons, FLAGGED)
        waits = self._waits.get(agent["state"], {})
        # an ended session's lease is recorded first: the lane it ended in decides whether the task keeps its holder
        if self._care_for_session(agent, [fact for fact in waits if fact == "session_ended"]):
            return True
        requests = _FREEZES if frozen else _REQUEST_ROWS  # a frozen task keeps its lane
        choice = self._carry_requests(agent, [fact for fact in requests if fact in waits], waits, observed, digest)
        if choice is None and not frozen:
            choice = self._choose_lane(agent, waits, observed, digest)
        # `session_open` cleans up one visit to a lane, which a move ends, and withdraws the start that a release waiting
        # for room is waiting on
        done = {"session_ended"} | ({"session_open"} if choice in (_Choice.MOVED, _Choice.ROOM) else set())
        faulted = self._care_for_session(agent, [fact for fact in waits if fact in _SESSION_STAYS - done])
        if choice is None and agent["state"] == self._feed.roles.working:
            self._log_unready(agent)
        return choice is _Choice.MOVED or faulted

    def _carry_requests(
        self: TaskActor,
        agent: dict[str, Any],
        requests: list[str],
        waits: Mapping[str, str],
        observed: float,
        digest: str,
    ) -> _Choice | None:
        """Answer a request nothing is carried out of, then carry out the one pending."""
        if "archive_requested" in requests and (dropped := derivation.archive_dropped(self._port, agent)):
            self._answer_request(agent, dropped, digest)
        if "landed_requested" in requests and (refused := derivation.landed_refused(self._port, agent)):
            self._answer_request(agent, refused, digest)
        return self._first_row(agent, requests, waits, observed, digest)

    def _choose_lane(
        self: TaskActor, agent: dict[str, Any], waits: Mapping[str, str], observed: float, digest: str
    ) -> _Choice | None:
        """Write the first move the task's lane waits on whose fact holds, a holder's park or ask among them; the requests
        `_carry_requests` reads and the session rows are not its own."""
        # a dead wait is released at detection, before any release it would block
        if "overdue" in waits and (released := self._drop_ended_waits(agent, digest)) is not None:
            return _choice(released)
        lane_rows = [fact for fact in waits if fact not in _REQUEST_ROWS and fact not in _SESSION_STAYS]
        return self._first_row(agent, lane_rows, waits, observed, digest)

    def _first_row(
        self: TaskActor,
        agent: dict[str, Any],
        facts: list[str],
        waits: Mapping[str, str],
        observed: float,
        digest: str,
    ) -> _Choice | None:
        for fact in facts:
            if (choice := self._row(agent, fact, waits[fact], observed, digest)) is not None:
                return choice
        return None

    def _row(
        self: TaskActor, agent: dict[str, Any], fact: str, event: str, observed: float, digest: str
    ) -> _Choice | None:
        """Write the move `fact`'s row makes when it holds. A move already tried on these facts (`digest`), or one the
        board refuses, leaves the next row its turn: a Waiting task whose return to Review is refused still reaches
        Ready, and a move skipped is tried again once the facts digest changes. A transient refusal ends the choice
        instead: its facts are stale, so a later fact (a closed pull request's ask) must not win over the change that
        raced it (an archive request)."""
        name, roles = agent["id"], self._feed.roles
        target = self._target(agent, fact, event)
        try:
            held, ask_fields = self._held(fact, agent)
        except Exception as error:
            return _choice(self._fault(agent, f"fact {fact}", error))
        if held is None:
            return None
        evidence, comment = held
        idle = (fact in ("deps_unresolved", "criteria_checked") and derivation.no_progress_ask(agent)) or (
            fact == "pr_merged" and derivation.cleared_merge(self._port, agent)
        )
        if (
            fact == "deps_unresolved"
            and target
            and roles.outranks(agent["state"], target)
            and derivation.unanswered(agent)
            and not idle
        ):
            return (
                None  # the lane outranks the one the dependency leads to and its question is pending: a park drops it
            )
        if fact == "move_requested":
            event = f"{event}:{derivation.requested_lane(self._port, agent)}"  # the edge's own id, in the lookup and the History
            target = self._moves.get((agent["state"], event))
        if target is None or (self._is_closed(target) and event != "ARCHIVE"):
            return _choice(self._fault(agent, f"move {event}", self._no_move(agent["state"], event, target)))
        if not idle and self._bars(name, agent["state"], target, event):
            return None  # a parked question not yet answered outranks the wait: its answer derives the task again
        mid_turn = self._memory.has(name, "turn_open") and not self._memory.has(name, "stuck")
        if target == roles.attention and fact != "move_requested" and mid_turn:
            return None  # the operator is asked once the holder's turn ends
        if fact == "pr_ready" and target == agent["state"]:
            return None  # the enqueue holds no lane and writes nothing: later rows run, and keep their tried mark
        released = target == roles.working and agent["state"] == roles.waiting
        reserved = released and fact not in _OWN_ENTRIES  # only this pass's own reservation is its to give back
        # kept waiting until its session starts: the scheduler, another process, counts the slot from that row
        if reserved and not self._session_live(name) and not self._room(name, "resume", keep=True, reserve=True):
            logger.info("task actor: %s is released and stays in Waiting for room for its session", name)
            note_unsettled()  # `capacity_changed` derives it again once room frees
            return _Choice.ROOM
        if reserved:
            self._memory.keep(name, admitted=True)  # its slot is reserved: `_release` asks for none
        choice = self._move(agent, _Row(fact, event, target, evidence, comment, ask_fields, idle), observed, digest)
        if reserved and choice is not _Choice.MOVED:
            self._unreserve(name)
            self._stop_waiting(name, "resume")
        return choice

    def _target(self: TaskActor, agent: dict[str, Any], fact: str, event: str) -> str | None:
        if fact not in _RESUMES:
            return self._moves.get((agent["state"], event))
        roles = self._feed.roles  # started work resumes where it was; the rest is picked up again
        return self._moves.get(
            (agent["state"], f"{event}:{roles.working if self._started(agent['id']) else roles.ready}")
        )

    def _held(self: TaskActor, fact: str, agent: dict[str, Any]) -> tuple[Any, Mapping[str, Any]]:
        """What `fact` holds for `agent` and the ask fields its move stores; nothing for a question already answered."""
        held = FACTS.get(fact, lambda *_: None)(self._port, agent)
        if held is None:
            return None, {}
        if fact in _ASKS:
            if derivation.answer_to(agent, held[1]) is not None:
                return None, {}
            lifts = ["pull_request"] if fact == "pr_failing" else []
            return (held[0], operator_ask.render(held[1])), {"stuck": {"ask": held[1], "lifted_by": lifts}}
        if fact in _FAILURE_ASKS:
            return (held[0], operator_ask.render(held[1]["ask"])), {"stuck": held[1]}
        if fact == "ask_requested":
            self._feed.repin()  # the request is read past the pass's rows: reread the ask its park stored with it
            parked = self._feed.task(agent["id"], lean=True) or agent
            asked = derivation.asked_as(parked, held[1])
            if any(each["met"] for each in asked):
                return None, {}
            ask = next((each["ask"] for each in asked if isinstance(each["ask"], dict)), parked.get("ask"))
            return held, {"ask": ask} if ask else {}
        if fact != "deps_done_asked":
            return held, {}
        return held, {"stuck": agent["stuck"]} if agent.get("stuck") else {"ask": agent["ask"]}

    def _move(self: TaskActor, agent: dict[str, Any], row: _Row, observed: float, digest: str) -> _Choice | None:
        """Try `row`'s move once on these facts: a row that keeps the lane writes no move."""
        name, fact, target = agent["id"], row.fact, row.target
        sent = (agent["state"], row.event, row.evidence, digest)
        if self._was_tried(name, sent):
            return None
        self._try(name, sent)
        if target == agent["state"]:  # a stay: a freeze is carried out, any other fact holds the lane
            if fact in _FREEZES:
                self._freeze(agent, fact)
            return _Choice.HELD
        parked = (
            fact in ("wait_requested", "deps_unresolved")
            and agent["state"] == self._feed.roles.working
            and target == self._feed.roles.waiting
        )
        # kept before the move, which the reaper's signal can follow at once
        if parked and (wanted := self._request(agent)) is not None:
            self._memory.keep(name, parked_by=[wanted.by, self._wall()])
        if self._write_row(agent, row, observed, digest):
            self._after_move(name, row)
            return _Choice.MOVED
        if parked:
            self._memory.keep(name, parked_by=None)
        if fact in _START_FACTS and is_unsettled():
            self._owe(name, "derive", lambda: self._derive_overdue(name))  # the refusal armed no retry: this does
        # not tried: the file changed under a transient refusal, so the next pass judges it anew, no later fact
        return None if self._was_tried(name, sent) else _Choice.HELD

    def _write_row(self: TaskActor, agent: dict[str, Any], row: _Row, observed: float, digest: str) -> bool:
        name, fact, target, evidence = agent["id"], row.fact, row.target, row.evidence
        changes = self._row_changes(agent, row)
        dispatch = evidence if fact == "session_dispatched" else None  # (session, answered, at)
        if dispatch:
            self._deadlines.arm(_STARTED + name, self._wall() + shared._START_BOUND_S)
        merge = derivation.latest_merge(self._port, agent) if fact in _MERGE_FACTS else None
        merged, record = merge or (None, None)
        effects = effects_of(self._feed.roles, agent["state"], fact, target)
        return self._write(
            name,
            target,
            row.comment,
            observed,
            source=agent["state"],
            stale=changes,
            merged=merged,
            timed=self._merge_after_entry(agent, merged),
            received=self._store.merge_webhook_at(record["repo"], record["number"]) if record else None,
            effects=effects,
            start=REQUEST_START in effects and not agent["assignee"] and bool(agent["model"]),
            event=row.event,
            answer_refused=(lambda text, judged=evidence: self._answer_request(agent, text, digest, judged))
            if fact == "close_requested"
            else None,
            answer=evidence if fact == "answer_recorded" else "",
            session=dispatch[0] if dispatch else derivation.answer_session(agent) if fact == "answer_recorded" else "",
            dispatch=dispatch,
            parked=(
                f"{name} {self._start_failures[name].what}: {evidence}"
                if fact in _START_FACTS
                else f"{name} lost its session with no progress"
                if fact == "session_lost_spent"
                else ""
            ),
            ask_fields=row.ask_fields if target == self._feed.roles.attention else {},
            lifts_ask=row.idle,
        )

    def _row_changes(self: TaskActor, agent: dict[str, Any], row: _Row) -> dict[str, Any]:
        """The fields `row`'s move writes beside the lane."""
        fact = row.fact
        changes = derivation.stale(self._port, agent) if fact.startswith("deps_done") else {}
        if fact == "criteria_met":
            changes = {"startCriteria": start_criteria.released(agent["start_criteria"])}
        answered = fact == "deps_unresolved" and agent.get("ask") and not derivation.unanswered(agent)
        if (
            row.idle or answered
        ):  # an answered question, or the actor's own that a wait, finish or cleared merge replaces
            changes = {"ask": None}
        if fact == "deps_unresolved" and agent["dependencies"] and not derivation.unmet(self._port, agent):
            # parked on criteria: no listed dependency holds the task, and one would be a second release gate
            changes |= {"dependencies": [], "dependencyNeeds": []}
        if fact == "start_failed_board":
            # one release gate: a dependency that still holds the task gates the park by itself, and one that no
            # longer does is dropped, or it would release the task at once into the same fault
            event = {"id": self._deployed, "kind": "event", "subject": self._deployed}
            held_by = derivation.unmet(self._port, agent)
            spent = start_criteria.spent(agent["start_criteria"])  # its start met these, or each releases it at once
            changes = {"startCriteria": []} if held_by else {"startCriteria": [event, *spent], "dependencies": []}
        if fact == "session_dispatched":
            changes = {"assignee": row.evidence[0]}
        return changes

    def _after_move(self: TaskActor, name: str, row: _Row) -> None:
        """What a written move answers: a spent loss, a failed start or the operator's feedback."""
        fact = row.fact
        if fact == "session_lost_spent":
            self._memory.keep(name, resumes=None, lost=None, resume_held=None, unreachable=None)
            if heard := self._session_of(name):
                self._memory.keep(name, lost_answered=heard.seq)
        if fact in _START_FACTS:  # the start's failure is answered: the scheduler's record of it is taken back
            failure = self._start_failures.pop(name, None)
            if fact == "start_failed" and failure is not None and failure.unstarted:
                self._keep_start_ask(name, row.comment)
            if self._state is not None:
                start_requests.forgive(self._state, name)
        if fact == "operator_pushback" and not self._wake_holder(name, "FEEDBACK", row.evidence):
            logger.warning("task actor: the log refused the feedback wake of %s: its holder was not told", name)

    def _care_for_session(self: TaskActor, agent: dict[str, Any], facts: list[str]) -> bool:
        """Carry out each of the session rows `facts` that holds, in order. Say whether a fact that failed moved the
        task."""
        for fact in facts:
            try:
                held = FACTS[fact](self._port, agent)
            except Exception as error:
                return self._fault(agent, f"fact {fact}", error)
            if held is not None:
                self._session_row(fact, agent, held[0])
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
