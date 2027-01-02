"""Touching a task: carry out its pending request, else move it to the lane its rules pick."""

import hashlib
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, NamedTuple

from starpulse.actor.adapters.inbound.shared import (
    _STARTED,
    CATCHING,
    _lint_record,
    _view,
    logger,
    note_unsettled,
    one_pass,
)
from starpulse.actor.model import TaskTouched, Trigger, derivation, move_rules
from starpulse.actor.model.effects import REQUEST_START, effects_of
from starpulse.actor.model.lane_moves import Pick, kept, pick_lane, present
from starpulse.actor.model.move_rules import reads_field, session_field
from starpulse.board.model import start_criteria
from starpulse.board.model.acceptance import open_criteria
from starpulse.board.model.bindings import SESSION_FIELDS
from starpulse.board.model.claims import freeze_refusal, freezer_session, unfreeze_refusal
from starpulse.board.model.writes import FLAGGED, OPERATOR, Written, settling
from starpulse.contracts.values.task_values import LiftName
from starpulse.event_log.asks import start_requests

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

lazy from starpulse.contracts.tasks import operator_ask

#: The touch causes that name a source; any other cause names a task or a subject, so its trigger is the source.
_TOUCH_SOURCES = frozenset(
    {
        "record",
        "holds read",
        "deadline",
        "resumed_phase",
        "pull requests projected",
        "pull request store saved",
        "merge webhook",
        "main checks run",
        "session settled",
    }
)
#: The fields whose event parks a task in Needs attention on an ask of their own, which the field holds typed.
_ASKS = (
    "past_deadline",
    "failing_pulls",
    "closed_pulls",
)
#: The fields that park a task whose holder or start failed, on a stuck mark that an earlier answer never settles.
_FAILURE_ASKS = ("failed_start", "lost_again")
#: The only requests a frozen task takes: to freeze it again or to lift the freeze.
_FREEZES = ("requests:freeze", "requests:unfreeze")
#: How a freeze's `at` is written, in the board's zone.
_FROZEN_AT = "%Y-%m-%d %H:%M"
#: The rows that carry out a pending archive, close, freeze or hand move, in the order they are read, all before any
#: lane is chosen: an archive or close outranks every release, so a dependent stripped of an archived dependency still
#: archives. A holder's own park and ask are facts of the lane's rules.
_REQUEST_ROWS = ("requests:archive", "requests:close", *_FREEZES, "requests:move")
#: A rule testing only these releases a wait: its one event leads to In Progress for a task a session was dispatched to,
#: else to Ready.
_RESUMES = frozenset(("unblocked", "heard_waits"))
#: The fields that park a task whose start failed.
_START_FIELDS = ("failed_start", "board_start_failure")
#: The facts whose move into In Progress releases nothing: the operator's own word, the task's session resuming a phase,
#: or a not-green pull request.
_OWN_ENTRIES = ("owed_criteria", "resumed_phase")


class _Choice(Enum):
    """How the choice of a task's lane ended; nothing to do, and a request that leaves the next its turn, answer None."""

    MOVED = "moved"
    HELD = "held"  # the task keeps its lane: a freeze, a raced write or a fault
    ROOM = "room"  # a release waits for room for its session


class _Row(NamedTuple):
    """A request or a lane move that holds: its fact, the edge it fires and what the fact holds."""

    fact: str
    event: str
    target: str
    evidence: Any
    comment: str
    ask_fields: Mapping[str, Any]  # the `ask` or `stuck` mark a move into Needs attention stores
    idle: bool  # the move lifts an ask of the actor's own


def _named(fact: str) -> str:
    # a rule's whole condition also tests every rule it gives way to: too long for a comment
    return " and ".join(sorted(present(fact))) or fact


def _no_rule_refuses(verdict: Written) -> bool:
    """Whether a judged move is refused by no board rule: a write that then fails is met and handled at the write."""
    return verdict.ok or verdict.transient or not verdict.lint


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
        self._feed.hold_rows(agent["dependencies"])
        dependencies = []
        for dependency in agent["dependencies"]:
            other = self._feed.task(dependency, lean=True)
            dependencies.append((dependency, self._cleared(dependency), other and _view(other)))
        pulls = [(url, self._pull_state(url)) for url in agent["prs"]]
        timed = agent["state"] in self._timed_lanes
        deadline = derivation.deadline(self._port, agent) if timed else None
        facts = (
            name,
            self._viewed(agent),
            _lint_record(agent),
            agent.get("type"),
            dependencies,
            pulls,
            not open_criteria(agent.get("criteria", ())) and self._arm_run_end(name),  # a run holds the close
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
        # A derivation reads its dependencies' rows under the lock: it judges and writes the move on them in one hold,
        # and `repin` would drop a row read before it once the read model moved. Read one at a time, they were 40% of the
        # held samples of a record change's derivation (30 s Austin samples of the pulls worker).
        with self._feed.pinned_rows(names):  # one read of every row the pass starts on, and one of their dependencies
            self._feed.hold_rows([*names, *(each for name in names for each in self._open.seen.get(name, ("", ()))[1])])
            moved = set()
            for name in names:
                unchanged, digest = self._waiting_unchanged(name)
                if not unchanged and self._derive(name, observed, digest):
                    moved.add(name)
            return moved

    def _waiting_unchanged(self: TaskActor, name: str) -> tuple[bool, str]:
        """Whether a Waiting task's facts digest to what it was last derived on, so touching it again has nothing to
        derive; its deadline is armed again, as a derivation would. With it the digest read, empty when none was."""
        if self._open.seen.get(name, ("",))[0] != self._feed.roles.waiting:
            return False, ""
        self._feed.repin()  # a write earlier in the pass may have ended a dependency
        agent = self._feed.task(name, lean=True)
        digest = "" if agent is None else self._digest(agent)
        if agent is None or self._derived.get(name) != digest:
            return False, digest
        self._arm(name, agent)
        return True, digest

    @staticmethod
    def _webhooks(names: Iterable[str], cause: str) -> list[TaskTouched]:
        return [TaskTouched(name, Trigger.ON_WEBHOOK, cause) for name in names]

    def _derive(self: TaskActor, name: str, observed: float, digest: str = "") -> bool:
        """Derive the task's lane, time the derivation, and note the facts it settled on. Say whether
        it moved the task to another lane. `digest` is the facts' digest the caller just read, taken again only when
        something changed since."""
        if self._feed.repin():
            digest = ""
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
        with one_pass() as this:  # the pass reads the task's record once, and again after a write
            if self._memory.has(name, "lift_owed"):
                self._lift_start_ask(name)
                self._feed.repin()
                agent = self._feed.task(name, lean=True) or agent
                digest = ""
            if self._meet_criteria(agent):
                self._feed.repin()
                agent = self._feed.task(name, lean=True) or agent
                digest = ""
            digest = digest or self._digest(agent)
            if (fault := self._memory.of(name).get("fault")) and fault[0] != agent["state"]:
                self._memory.keep(
                    name, fault=None
                )  # the task left the faulted lane: a fault met again on its return is written again
            started = self._clock()
            try:
                with (
                    self._memory.batched()
                ):  # the facts' holds merge: one that undoes another's leaves nothing to write
                    moved = self._derive_lane(name, agent, observed, digest)
                    # a frozen task's holds are not read, so the one it was frozen under stands
                    if not (this.held or agent.get("frozen")) and self._memory.has(name, "hold"):
                        self._memory.keep(name, refused=None, hold=None)
                    if not moved:
                        self._owner_ready(agent)
            except Exception as error:
                self._fault(agent, "derive", error)
                moved = False
            finally:
                self._timed_derive(agent["state"], this.hooked, self._clock() - started)
            self._feed.repin()
            self._tell_question(name)  # the pass's own move may have raised it
            kept = self._memory.of(name)
            if this.unsettled or "pin_held" in kept or "move_refused" in kept:
                self._derived.pop(name, None)  # its hold, failure or refusal can end with no fact of the task changing
            else:
                self._derived[name] = digest
            return moved

    def _reopen_completed(self: TaskActor, name: str, observed: float) -> bool:
        # a completed Done task is archived, so `feed.task` leaves it out: `held` alone reaches its move request
        agent = self._feed.held(name, lean=True)
        if agent is None or getattr(self._request(agent), "kind", "") != "move":
            return False
        return self._derive_lane(name, agent, observed, self._digest(agent))

    def _derive_lane(self: TaskActor, name: str, agent: dict[str, Any], observed: float, digest: str) -> bool:
        """Carry out or answer the task's pending request, else choose its lane, then look after its session whether or
        not it moved. Say whether the task moved."""
        self.metrics.derivations[name] += 1
        self._arm(name, agent)
        frozen = agent.get("frozen")
        if agent["state"] in self._sweep_lanes and not frozen and (reasons := self._stuck(agent)):
            self._note_hold(agent, reasons, FLAGGED)
        waits = self._waits.get(agent["state"], {})
        # an ended session's lease is recorded first: the lane it ended in decides whether the task keeps its holder
        self._care_for_session(agent, [fact for fact in waits if session_field(fact) == "ended_session"])
        carried = _FREEZES if frozen else _REQUEST_ROWS  # a frozen task keeps its lane
        requests = [fact for request in carried for fact in waits if reads_field(fact, request)]
        choice = self._carry_requests(agent, requests, waits, observed, digest)
        if choice is None:
            choice = self._choose_lane(agent, waits, observed, digest)
        if any(reads_field(fact, "unused_answer") for fact in waits) and choice is not _Choice.MOVED and not frozen:
            self._tell_held_answer(agent)
        # `open_session` cleans up one visit to a lane, which a move ends, and withdraws the start that a release waiting
        # for room is waiting on
        done = {"ended_session"} | ({"open_session"} if choice in (_Choice.MOVED, _Choice.ROOM) else set())
        cared = SESSION_FIELDS - done - {"lost_session"}
        # a lost holder is looked after only where no move rule held: its `session_due` rules say what is done
        lost = ["lost_session"] if choice is None else []
        self._care_for_session(agent, [fact for fact in waits if session_field(fact) in cared] + lost)
        if choice is None and agent["state"] == self._feed.roles.working:
            self._log_unready(agent)
        return choice is _Choice.MOVED

    def _carry_requests(
        self: TaskActor,
        agent: dict[str, Any],
        requests: list[str],
        waits: Mapping[str, str],
        observed: float,
        digest: str,
    ) -> _Choice | None:
        """Answer a request nothing is carried out of, then carry out the one pending."""
        if any(reads_field(fact, "requests:archive") for fact in requests) and (
            dropped := derivation.archive_dropped(self._port, agent)
        ):
            self._answer_request(agent, dropped, digest)
        for fact in requests:
            if (choice := self._carry(agent, fact, waits[fact], observed, digest)) is not None:
                return choice
        return None

    def _carry(
        self: TaskActor, agent: dict[str, Any], fact: str, event: str, observed: float, digest: str
    ) -> _Choice | None:
        """Write the move the pending request `fact` reads makes. A lane the operator chose is kept until the task's
        facts next change."""
        name = agent["id"]
        target = self._moves.get((agent["state"], event))
        try:
            fact = move_rules.met(self._port, agent, fact)
            held, ask_fields = self._held(fact, agent)
        except Exception as error:
            self._fault(agent, f"fact {_named(fact)}", error)
            return _Choice.HELD
        if held is None:
            return None
        if reads_field(fact, "requests:move"):
            event = f"{event}:{derivation.requested_lane(self._port, agent)}"  # the edge's own id, in the lookup and the History
            target = self._moves.get((agent["state"], event))
        if target is None or (self._is_closed(target) and event != "ARCHIVE"):
            self._fault(agent, f"move {event}", self._no_move(agent["state"], event, target))
            return _Choice.HELD
        if self._bars(name, agent["state"], target, event):
            return None
        # A session taking its Needs attention task back to work is a resume, not a lane chosen by hand: its facts move
        # it on. Read before the move, which settles the request.
        placing = reads_field(fact, "requests:move") and not self._holder_resumes(agent, target)
        choice = self._move(agent, _Row(fact, event, target, *held, ask_fields, False), observed, digest)
        if placing and choice is _Choice.MOVED:
            self._memory.keep(name, placed=[target])  # its facts are read at the first pass that finds it there
        return choice

    def _holder_resumes(self: TaskActor, agent: dict[str, Any], target: str) -> bool:
        roles, request = self._feed.roles, self._request(agent)
        resumed = (agent["state"], target) == (roles.attention, roles.working)
        return resumed and request is not None and request.by != OPERATOR

    def _placing(self: TaskActor, agent: dict[str, Any]) -> list[Any]:
        """The lane, a digest of the facts the lane's rules read and the newest event's dispatch time: what `kept`
        compares with the placement by hand."""
        name = agent["id"]
        request, seen = self._request(agent), self._port.session(name)
        facts = (
            _lint_record(agent),
            agent.get("criteria"),
            agent.get("start_criteria"),
            [(each, self._cleared(each)) for each in agent["dependencies"]],
            [(url, self._pull_state(url)) for url in agent["prs"]],
            sorted(self._watching.heard.get(name, ())),
            request.version if request and request.kind != "move" else None,
            agent.get("ask"),
            agent.get("stuck"),
        )
        dispatched = seen.at if seen and seen.event == derivation.SESSION_DISPATCHED else None
        # Added only when it holds: a marker on every task would change every stored digest and end every placement
        if agent["state"] in self._timed_lanes and derivation.past_deadline(self._port, agent):
            facts = (*facts, "overdue")  # the marker stored digests hold: another one would end each such placement
        return [agent["state"], hashlib.sha1(repr(facts).encode(), usedforsecurity=False).hexdigest()[:16], dispatched]

    def _choose_lane(
        self: TaskActor, agent: dict[str, Any], waits: Mapping[str, str], observed: float, digest: str
    ) -> _Choice | None:
        """Move the task to the lane its rules pick (`pick_lane`), handing it the facts, the guards and the verdict of
        the board's rules for entering Review."""
        name, roles = agent["id"], self._feed.roles
        # a dead wait is released at detection, before any release it would block
        if (
            any(reads_field(fact, "past_deadline") for fact in waits)
            and not agent.get("frozen")
            and (released := self._drop_ended_waits(agent, digest)) is not None
        ):
            return _Choice.MOVED if released else _Choice.HELD
        placed = self._memory.of(name).get("placed")
        now = self._placing(agent) if placed else ()
        if placed == [agent["state"]]:
            self._memory.keep(name, placed=(placed := now))
        if kept(agent, placed, now):
            return None
        if placed:
            self._memory.keep(name, placed=None)
        unmet: list[Written] = []
        reading = [""]
        met: dict[str, str] = {}  # each rule that held, as only what is true of the task

        def holds(
            fact: str, read: Callable[[str], derivation.Held]
        ) -> tuple[tuple[Any, str], Mapping[str, Any]] | None:
            reading[0] = fact
            met[fact] = move_rules.met(self._port, agent, fact, read)
            held, ask_fields = self._held(met[fact], agent, read)
            return None if held is None else (held, ask_fields)

        def barred(watched: str, target: str, comment: str) -> bool:
            fact = met[watched]
            # a board rule may hold a finished task on its open pull request: it keeps its lane, with no fault
            closing = target == roles.done and reads_field(fact, "finished_unmerged", "finished_merge")
            if closing and derivation.open_pull(self._port, agent) and not self._passes(agent, target, comment):
                return True
            if self._lifts_ask(agent, fact):
                return False
            # a lane that outranks the one a dependency leads to keeps its pending question: a park drops it
            outranked = reads_field(fact, "open_dependencies") and roles.outranks(agent["state"], target)
            if outranked and derivation.unanswered(agent):
                return True
            return self._bars(name, agent["state"], target, waits[watched])

        def may_move(fact: str, target: str, comment: str) -> bool:
            if barred(fact, target, comment):
                return False
            return target != roles.review or self._review_passes(agent, met[fact], comment, unmet)

        try:
            pick = pick_lane(
                agent["state"],
                waits,
                roles,
                turn_open=derivation.open_turn(self._port, agent) is not None,
                work_out=lambda field: self._worked_out(agent, field),
                holds=holds,
                target_of=lambda fact: self._target(agent, met[fact], waits[fact]),
                may_move=may_move,
            )
        except Exception as error:
            self._fault(agent, f"fact {_named(reading[0])}", error)
            return _Choice.HELD
        if pick is not None:
            return self._take(agent, pick._replace(fact=met[pick.fact]), waits[pick.fact], observed, digest)
        if unmet and agent["state"] in (roles.working, roles.ready):  # a merged Ready task has no other way to close
            return self._report_unmet(agent, unmet[0])
        return None

    def _passes(self: TaskActor, agent: dict[str, Any], target: str, comment: str) -> bool:
        """Whether the board's rules pass the move into `target` that makes `comment`. Nothing is written."""
        verdict = self._judged(agent["id"], {"status": target}, comment, None)
        return _no_rule_refuses(verdict)

    def _review_passes(self: TaskActor, agent: dict[str, Any], fact: str, comment: str, unmet: list[Written]) -> bool:
        """Whether the board's rules for entering Review pass the move `fact` makes; a rule's refusal goes in `unmet`.
        Nothing is written. A judgement that refuses by no rule passes: the write meets it again and handles it."""
        name = agent["id"]
        dropped = derivation.stale(self._port, agent) if reads_field(fact, "reviewable") else {}
        verdict = self._judged(name, {"status": self._feed.roles.review, **dropped}, comment, None)
        if _no_rule_refuses(verdict):
            return True
        self._memory.keep(name, move_refused=True)  # a policy write derives the task again
        unmet.append(verdict)
        return False

    def _report_unmet(self: TaskActor, agent: dict[str, Any], verdict: Written) -> _Choice | None:
        """Tell the holder what the Review rules still miss; with no live session to tell, the task goes to Needs
        attention with the reason."""
        target = self._feed.roles.review
        if self._tell_refusal(agent["id"], verdict.output):
            return None
        self._fault_refused(agent, target, verdict)
        return _Choice.HELD

    def _lifts_ask(self: TaskActor, agent: dict[str, Any], fact: str) -> bool:
        """Whether the move of `fact` lifts an ask of the actor's own, or one its subject made moot."""
        if reads_field(fact, "moot_question"):
            return True
        if reads_field(fact, "finished_merge", "finished_unmerged", "unproven"):
            return derivation.lifts_ask(self._port, agent)
        return reads_field(fact, "open_dependencies", "requests:wait") and derivation.no_progress_ask(agent)

    def _take(
        self: TaskActor, agent: dict[str, Any], pick: Pick, event: str, observed: float, digest: str
    ) -> _Choice | None:
        """Write the move the rules picked, holding a release out of Waiting that a rule wakes until there is room for its
        session."""
        name, roles, fact, target = agent["id"], self._feed.roles, pick.fact, pick.target
        if target is None or self._is_closed(target):
            self._fault(agent, f"move {event}", self._no_move(agent["state"], event, target))
            return _Choice.HELD
        (evidence, comment), ask_fields = pick.held
        # with no rule to wake it no session starts, so the release needs no slot
        released = (
            target == roles.working and agent["state"] == roles.waiting and self._port.wakes_release(agent, target)
        )
        reserved = released and not reads_field(
            fact, *_OWN_ENTRIES
        )  # only this pass's own reservation is its to give back
        # kept waiting until its session starts: the scheduler, another process, counts the slot from that row
        if reserved and not self._session_live(name) and not self._room(name, "resume", keep=True, reserve=True):
            logger.info("task actor: %s is released and stays in Waiting for room for its session", name)
            note_unsettled()  # `capacity_changed` derives it again once room frees
            return _Choice.ROOM
        if reserved:
            self._memory.keep(name, admitted=True)  # its slot is reserved: `_release` asks for none
        row = _Row(fact, event, target, evidence, comment, ask_fields, self._lifts_ask(agent, fact))
        choice = self._move(agent, row, observed, digest)
        if reserved and choice is not _Choice.MOVED:
            self._unreserve(name)
            self._stop_waiting(name, "resume")
        return choice

    def _target(self: TaskActor, agent: dict[str, Any], fact: str, event: str) -> str | None:
        if not present(fact) <= _RESUMES:
            return self._moves.get((agent["state"], event))
        roles = self._feed.roles  # started work resumes where it was; the rest is picked up again
        return self._moves.get(
            (agent["state"], f"{event}:{roles.working if self._started(agent['id']) else roles.ready}")
        )

    def _worked_out(self: TaskActor, agent: dict[str, Any], field: str) -> derivation.Held:
        """What `field` holds for the rules that choose a lane; nothing for a question already answered."""
        held: Any = derivation.FIELDS[field](self._port, agent)
        if held is None:
            return None
        if field in _ASKS and derivation.answer_to(agent, held[1]) is not None:
            return None
        if field == "requests:ask":
            self._feed.repin()  # the request is read past the pass's rows: reread the ask its park stored with it
            if any(each["met"] for each in derivation.asked_as(self._parked(agent), held[1])):
                return None
        return held

    def _parked(self: TaskActor, agent: dict[str, Any]) -> dict[str, Any]:
        return self._feed.task(agent["id"], lean=True) or agent

    def _held(
        self: TaskActor, fact: str, agent: dict[str, Any], read: Callable[[str], derivation.Held] | None = None
    ) -> tuple[Any, Mapping[str, Any]]:
        """What `fact` holds for `agent` and the ask fields its move stores."""
        held: Any = move_rules.holds(self._port, agent, fact, read)  # what its second item is depends on the fact
        if held is None:
            return None, {}
        if reads_field(fact, *_ASKS):
            lifts = [LiftName.PULL_REQUEST] if reads_field(fact, "failing_pulls") else []
            return (held[0], operator_ask.render(held[1])), {"stuck": {"ask": held[1], "lifted_by": lifts}}
        if reads_field(
            fact, "unmet_sign_off"
        ):  # asked anew each time: the work an answer sent back is put to the operator again
            return (held[0], operator_ask.render(held[1])), {
                "stuck": {"ask": held[1], "lifted_by": [LiftName.SIGN_OFF]}
            }
        if reads_field(fact, *_FAILURE_ASKS):
            return (held[0], operator_ask.render(held[1]["ask"])), {"stuck": held[1]}
        if reads_field(fact, "requests:ask"):
            parked = self._parked(agent)
            asked = derivation.asked_as(parked, held[1])
            ask = next((each["ask"] for each in asked if isinstance(each["ask"], dict)), parked.get("ask"))
            return held, {"ask": ask} if ask else {}
        if not reads_field(fact, "question"):
            return held, {}
        return held, {"stuck": agent["stuck"]} if agent.get("stuck") else {"ask": agent["ask"]}

    def _move(self: TaskActor, agent: dict[str, Any], row: _Row, observed: float, digest: str) -> _Choice | None:
        """Try `row`'s move once on these facts: a request that keeps the lane writes no move."""
        name, fact, target = agent["id"], row.fact, row.target
        sent = (agent["state"], row.event, row.evidence, digest)
        if self._was_tried(name, sent):
            return None
        self._try(name, sent)
        if target == agent["state"]:  # a stay: a freeze is carried out, any other fact holds the lane
            if reads_field(fact, *_FREEZES):
                self._freeze(agent, fact)
            return _Choice.HELD
        parked = (
            reads_field(fact, "requests:wait", "open_dependencies")
            and agent["state"] == self._feed.roles.working
            and target == self._feed.roles.waiting
        )
        # kept before the move, which a policy's sleep can follow at once
        if parked and (wanted := self._request(agent)) is not None:
            self._memory.keep(name, parked_by=[wanted.by, self._wall()])
        if self._write_row(agent, row, observed, digest):
            self._after_move(name, row)
            return _Choice.MOVED
        if parked:
            self._memory.keep(name, parked_by=None)
        # not tried: a transient refusal owes the next pass, which judges the move anew with no later fact
        return None if self._was_tried(name, sent) else _Choice.HELD

    def _write_row(self: TaskActor, agent: dict[str, Any], row: _Row, observed: float, digest: str) -> bool:
        name, fact, target, evidence = agent["id"], row.fact, row.target, row.evidence
        changes = self._row_changes(agent, row)
        dispatch = evidence if reads_field(fact, "dispatch_in") else None  # (session, answered, at)
        if dispatch:
            self._deadlines.arm(_STARTED + name, self._wall() + self._limits.attach_s)
        merge = derivation.latest_merge(self._port, agent) if reads_field(fact, "finished_merge") else None
        merged, record = merge or (None, None)
        effects = effects_of(self._feed.roles, agent["state"], fact, target)
        answered = reads_field(fact, "unused_answer")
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
            if reads_field(fact, "requests:close")
            else None,
            answer=evidence if answered else "",
            session=dispatch[0] if dispatch else derivation.answer_session(agent) if answered else "",
            dispatch=dispatch,
            parked=(
                f"{name} {self._start_failures[name].what}: {evidence}"
                if reads_field(fact, *_START_FIELDS)
                else f"{name} lost its session with no progress"
                if reads_field(fact, "lost_again")
                else ""
            ),
            ask_fields=row.ask_fields if target == self._feed.roles.attention else {},
            lifts_ask=row.idle,
        )

    def _row_changes(self: TaskActor, agent: dict[str, Any], row: _Row) -> dict[str, Any]:
        """The fields `row`'s move writes beside the lane."""
        fact = row.fact
        changes: dict[str, Any] = {}
        if reads_field(fact, "unblocked", "heard_waits"):
            changes |= derivation.stale(self._port, agent)
        if reads_field(fact, "heard_waits"):
            changes |= {"startCriteria": start_criteria.released(agent["start_criteria"])}
        waiting = reads_field(fact, "open_dependencies")
        answered = waiting and agent.get("ask") and not derivation.unanswered(agent)
        if (
            row.idle or answered
        ):  # an answered question, or the actor's own that a wait, finish or cleared merge replaces
            # its own ask owes no answer: left unmet, the criterion bars the next park
            changes = {"ask": None} | ({start_criteria.WITHDRAW_ASK: True} if row.idle else {})
        if reads_field(fact, "board_start_failure"):
            event = {"id": self._deployed, "kind": start_criteria.EVENT, "subject": self._deployed}
            spent = start_criteria.spent(agent["start_criteria"])  # its start met these, or each blocks it again
            changes = {"startCriteria": [event, *spent]}
        if reads_field(fact, "dispatch_in"):
            changes = {"assignee": row.evidence[0]}
        return changes

    def _after_move(self: TaskActor, name: str, row: _Row) -> None:
        """What a written move answers: a spent loss, a failed start or the operator's feedback."""
        fact = row.fact
        if reads_field(fact, "lost_again"):
            self._memory.keep(name, resumes=None, lost=None, resume_held=None, unreachable=None)
            if heard := self._session_of(name):
                self._memory.keep(name, lost_answered=heard.seq)
        if reads_field(
            fact, *_START_FIELDS
        ):  # the start's failure is answered: the scheduler's record of it is taken back
            self._start_failures.pop(name, None)
            if self._state is not None:
                start_requests.forgive(self._state, name)
        if reads_field(fact, "owed_criteria") and not self._tell(name, "criteria_owed", row.evidence, "FEEDBACK"):
            logger.warning("task actor: the log refused the feedback wake of %s: its holder was not told", name)

    def _care_for_session(self: TaskActor, agent: dict[str, Any], facts: list[str]) -> None:
        """Carry out each of the session rows `facts` that holds, in order, stopping at one that fails."""
        for fact in facts:
            try:
                fact = move_rules.met(self._port, agent, fact)
                held = move_rules.holds(self._port, agent, fact)
            except Exception as error:
                self._fault(agent, f"fact {_named(fact)}", error)
                return
            if held is not None:
                self._session_row(fact, agent, held[0])

    def _drop_ended_waits(self: TaskActor, agent: dict[str, Any], digest: str) -> bool | None:
        """Release a Waiting task from a wait that can never end, with no ask: the dependency is dropped. None while every
        wait is live; else whether a release was written."""
        name = agent["id"]
        if not (lost := derivation.lost(self._port, agent)):
            return None
        sent = (agent["state"], "dead", tuple(lost), digest)
        if self._was_tried(name, sent):
            return False
        self._try(name, sent)
        kept = [dependency for dependency in agent["dependencies"] if dependency not in lost]
        written = self._apply(
            name,
            {"dependencies": kept},
            f"Dropped dead dependency: {'; '.join(lost.values())}.",
        )
        if not written.ok:
            logger.warning("task actor: the dependency of %s was not dropped: %s", name, written.output)
            self._refused_by(written)
            if written.transient:
                note_unsettled()
                self._untry(name)  # tried again on the next derivation
        return written.ok

    def _answer_request(self: TaskActor, agent: dict[str, Any], text: str, digest: str, judged: str = "") -> None:
        """Answer a request the actor carries out nothing of (an archive a merged pull request dropped,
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
        its requester forbids it. Freezing is open to the operator and, on a task a session started, to an agent that does
        not hold it; lifting it to the operator and the requester the freeze names."""
        name, frozen = agent["id"], agent.get("frozen") or {}
        freezing = reads_field(fact, "requests:freeze")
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
        elif freezing and (refusal := freeze_refusal(name, agent["assignee"], who)):
            text = f"Freeze refused: {refusal}."
        elif freezing:
            at = datetime.fromtimestamp(self._wall(), self._feed.zone).strftime(_FROZEN_AT)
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
            logger.warning(
                "task actor: the %s of %s was not written: %s",
                "freeze" if freezing else "unfreeze",
                name,
                written.output,
            )
            if written.transient:  # not a refusal: the next pass carries the request out
                note_unsettled()
                self._untry(name)
            else:
                self._refused_by(written)
        elif changes == {"frozen": {}} and agent["state"] == self._feed.roles.working:
            began = datetime.strptime(frozen["at"], _FROZEN_AT).replace(tzinfo=self._feed.zone)
            self._count_freeze(agent, began.timestamp())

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
