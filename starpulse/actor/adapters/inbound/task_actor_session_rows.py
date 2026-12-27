"""Harness events and the session rows they land on a task."""

from contextlib import nullcontext
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor_shared import _AT_WORK, _RETRY, _STOPPED, _run_left, logger
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.actor.model.derivation import SessionEvent
from starpulse.actor.model.effects import TELL_HOLDER, effects_of
from starpulse.board.adapters.holder_idle import DISPATCHED, HARNESS_MACHINE, STARTED
from starpulse.board.model import start_criteria
from starpulse.contracts.sessions.signals import QUIETED, trails
from starpulse.event_log import usage_limits
from starpulse.harness.model.harness import WOKE
from starpulse.history.adapters.outbound import sieve
lazy from starpulse.sessions.identity import conversation, holds

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

#: Settles in a row that each say a hook kept their turn going, above which the task is parked.
_BLOCKED_STOPS = 5
_SETTLED = "SESSION_SETTLED"
_LANE_ENTERED = "LANE_ENTERED"  # the board moved the task into `lane`: not a harness event, the follower's other source
_HOST_BOOTED = "HOST_BOOTED"  # the host booted at `at`: the task's session was lost to it, no fault of the task's
#: The harness events that become a task's newest session event, and so touch it.
_ROW_EVENTS = frozenset(
    {derivation.SESSION_SETTLED, derivation.SESSION_ENDED, derivation.SESSION_REPLACED, derivation.SESSION_DISPATCHED}
)
_PROMPTED = frozenset({STARTED, "SESSION_DISPATCHED", "SESSION_ENDED"})  # each begins or closes a turn
_TURN_OVER = frozenset({_SETTLED, "SESSION_ENDED"})  # a stop alone is none: a reply exported mid-turn stops too
_RESTATING = _AT_WORK - {STARTED}  # a tool or skill use: of a session at work in an open turn, it says nothing new


class SessionRowsMixin:
    def session_moved(
        self: TaskActor, name: str, event: str, at: float | None = None, session: str = "", blocked: bool = False
    ) -> None:
        """The tail read harness `event`, which happened `at` (now when none), for `name`'s session: it is at work after a
        wake and until it stops, settles or ends. A wake older than its newest stop, settle or end wakes nothing: a tool
        or skill use exported late, or a start a server restart replays. A start answers the task's resume, so the next
        end is a loss of its own. An end of a `session` other than the holder leaves the holder's start its slot. A settle
        that is `blocked`, its turn kept going by a hook, counts towards the park; any other resets the count."""
        at = self._wall() if at is None else at
        if self._unheard(name, event, at):
            sieve.count("harness", "unheard", sieve.DROPPED)
            return
        sieve.count("harness", "unheard", sieve.KEPT)
        with self._lock, self._memory.batched():
            kept = self._memory.of(name)
            if event in _AT_WORK and at < kept.get("quiet", 0.0):
                return
            changes: dict[str, Any] = {}
            # A reopened session's first start is its launch, given nothing to read; the next is a prompt.
            reopening = event == STARTED and kept.get("reopened") in (True, "unanswered")
            if reopening:
                changes["reopened"] = "started"
            works = event in _AT_WORK and not reopening
            if event in QUIETED or event == derivation.SESSION_ENDED:
                changes["quiet"] = max(at, kept.get("quiet", at))
            if event == _STOPPED and self._end is not None and "entered_end" in kept and "stop_end" not in kept:
                changes["stop_end"] = (
                    True  # the session an end kept busy stopped: the end is its turn's, as a settle is
                )
                self._queue(name, lambda: self._end_closed(name))
            if event in WOKE and "slot_wanted" in kept:
                changes["slot_wanted"] = None  # a holder seen working waits for no slot
            if event != DISPATCHED:  # a session sent to the task says nothing of the one at work
                changes["at_work"] = True if works else None
            if (
                event in _TURN_OVER
            ):  # opens or closes the turn; the settle or end that closes one derives its task itself
                changes["turn_open"] = None
            elif works:
                changes["turn_open"] = True
            if event in _TURN_OVER and not blocked:
                changes["question_turn"] = None
            if event == _SETTLED:
                changes["reopened"] = None  # a turn ran in it: its next end is a loss of its own
            if event in _PROMPTED:
                changes.update(settles=None, turns=kept.get("turns", 0) + 1)
            elif event == _SETTLED:
                settles = kept.get("settles", 0) + 1 if blocked else 0
                changes["settles"] = None if settles > _BLOCKED_STOPS else settles or None
                if settles > _BLOCKED_STOPS:
                    turn = kept.get("turns", 0)
                    self._queue(name, lambda: self._stop_looped(name, turn))
            if event == STARTED:  # a session began or took a prompt: the harness event a resume waits for
                if "ending" in kept and (seen := self._session_of(name)):
                    changes["lost_answered"] = seen.seq  # it answers the end held for it: no later read finds that lost
                changes.update(resumed=None, release_due=None, revive=None, restarting=None, ending=None, stuck=None)
                changes.update(lost=None, unreachable=None, resume_held=None)  # a session at work answers a held loss
                self._sent(name)  # its slot stays held until the board counts it
                owed = self._retries.owed.pop(name, None)  # before the withdrawal, which leaves a start still owed
                self._stop_waiting(name)  # its process runs: no start waits
                if self._state is not None:
                    usage_limits.settle(self._state, name, at)
                self._deadlines.cancel(_RETRY + name)  # the start a retry waits to send came
                if owed:
                    self._queue(name, lambda: self._send_handed(name))  # handed lines it owed, the start did not carry
                if kept.get("answer_due"):  # asked again after the bound: the transcript may not show its prompt yet
                    self._retry_later(name, partial(self._submit_answer, name))
            self._memory.keep(name, **changes)
            if works and not kept.get("question_turn"):  # the turn on the board's own question is no work on it
                self._lift_start_ask(name)
        if event == derivation.SESSION_ENDED:
            holder = self._holder(name) if session else ""
            if not holder or holds(holder, session, self._feed.continuation(name)):
                self._give_back(name)

    def _unheard(self: TaskActor, name: str, event: str, at: float) -> bool:
        """Whether harness `event` changes nothing of `name`'s session, read without the lock so the many that do not never
        queue behind it: one exported late, or a tool or skill use of a session already at work in an open turn that
        holds no slot wanted and no failed start. The first use after a stop changes `at_work`, so it is heard."""
        kept = self._memory.of(name)
        return trails(event, at, kept.get("quiet")) or (
            event in _RESTATING
            and bool(kept.get("at_work") and kept.get("turn_open"))
            and not {"slot_wanted", "start_ask"} & kept.keys()
        )

    def _lift_start_ask(self: TaskActor, name: str) -> None:
        """Clear the mark of a start that failed, now that the task's holder is at work: it needs no operator answer, and
        a task parked on it returns to In Progress. A mark or ask that replaced it is kept."""
        if not self._memory.of(name).get("start_ask"):
            return
        agent = self._feed.task(name, lean=True)
        attention, working = self._feed.roles.attention, self._feed.roles.working
        if agent is None or working is None or agent["state"] != attention or "work" not in derivation.lifted_by(agent):
            return
        if not (event := self._event_into(attention, working, "RESUME")) or not self._write(
            name,
            working,
            "The start that failed no longer matters: its holder is at work.",
            self._clock(),
            agent["state"],
            {"ask": None, start_criteria.WITHDRAW_ASK: True},
            effects=[e for e in effects_of(self._feed.roles, agent["state"], "", working) if e != TELL_HOLDER],
            event=event,
            lifts_ask=True,
        ):
            return
        self._memory.keep(name, start_ask=None)

    def _stop_looped(self: TaskActor, name: str, turn: int) -> None:
        """A turn's Stop hook blocked more than `_BLOCKED_STOPS` times in a row: the task, if still In Progress, goes to
        Needs attention, as the session cannot end the turn the hook keeps resuming. A prompt since the count was met began
        another turn, which the blocked ones do not park."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if (
                agent is None
                or agent["state"] != self._feed.roles.working
                or self._memory.of(name).get("turns", 0) != turn
            ):
                return
            # its turn never ends, so the park waits for none, and no work of that turn lifts it out again
            self._memory.keep(name, stuck=True)
            self._fail_start(
                name,
                f"its Stop hook blocked the turn more than {_BLOCKED_STOPS} times in a row",
                "is stuck on a blocking Stop hook",
                ask="Which hook blocks, and how do you clear it?",
            )

    def gone_holder(self: TaskActor, name: str) -> str:
        """The session `name`'s assignee names when its process no longer runs, else empty (a person's name included): `follow_holder_idle` ends it at
        the start, as no exit watch saw a holder that died while the actor was down."""
        holder = str((self._read(name) or {}).get("assignee") or "")
        ids = conversation(holder, self._feed.continuation(name)) if holder else ()
        return holder if ids and all(self._session_gone(each) for each in ids) else ""

    def _unheld(self: TaskActor, name: str) -> bool:
        """Whether no running session, and no person, holds `name`."""
        return not self._holder(name) or bool(self.gone_holder(name))

    def _adopt_started(self: TaskActor, name: str, session: str) -> None:
        """Pin `session`, which started or took a prompt for `name`, as its holder when the task holds no running session:
        the session a resume started holds the task from its own start, whatever became of the start's answer or its
        dispatch. A running holder keeps the task, as does one whose id `session` declares its own, the holder's
        conversation under a new id; and only a lane that keeps a session takes one."""
        roles = self._feed.roles
        with self._lock:  # held across the pin, so a dispatch pinned meanwhile is not written over
            agent = self._feed.task(name, lean=True)
            if agent is None or agent["state"] not in (roles.working, roles.attention, roles.review):
                return
            holder = self._holder(name)
            if holder == session:  # its row is live before any pin: only the record says it was pinned
                holder = self._feed.recorded_assignee(name)
            if holder == session or self._session_gone(session) or holder and self._port.alive(name) is not False:
                return
            if holds(holder, session, self._feed.continuation(name)):
                return
            logger.info("task actor: %s holds no running session, so %s, which started for it, takes it", name, session)
            self._pin(
                name, session, "pin", again=lambda: self._adopt_started(name, session)
            )  # a held-up write is retried
            self._queue(name, partial(self._tell_question, name))  # its own write derives nothing

    def harness_event(
        self: TaskActor,
        name: str,
        event: str,
        at: float | None = None,
        session: str = "",
        rebind: bool = False,
        waiting: bool = False,
        lane: str = "",
        record: bool = True,
        blocked: bool = False,
    ) -> None:
        """The harness follower's one callback: `event` happened to the task `name` at `at` (now when none), to `session` when
        it names one. Every harness event moves the session's bookkeeping (awake, quiet, turns); a lane entered ends the
        session of a closed lane; the host's boot is no fault of the lost session's. A settle, an end and a dispatch become
        the task's newest session event, and the task is touched: the row its facts choose carries it out."""
        stamped, at = at is not None, self._wall() if at is None else at
        if event == _LANE_ENTERED:
            self.lane_entered(name, lane)
            return
        if event == _HOST_BOOTED:
            with self._lock:
                self._memory.keep(name, booted=at)
            return
        if event in (STARTED, derivation.SESSION_SETTLED) and session:  # a settle too: a model switch moves a turn on
            self._adopt_started(name, session)
        prev = None
        if stamped and event in _ROW_EVENTS:  # only a row event is told from its repeat: no other takes the lock here
            with self._lock:
                prev = self._memory.of(name).get("session_event")
        again = prev and tuple(prev[:4]) == (event, session, at, rebind)  # the feed delivers it again
        # A settle closes the turn and becomes the session event under one hold, so no derivation reads it half kept.
        with self._lock if event == derivation.SESSION_SETTLED else nullcontext():
            if event != derivation.SESSION_REPLACED and not (
                again and event in _ROW_EVENTS
            ):  # its first delivery counted
                self.session_moved(name, event, at, session, blocked)
            if event not in _ROW_EVENTS or not record:
                return
            with self._lock, self._memory.batched():
                kept = self._memory.of(name)
                if event == derivation.SESSION_SETTLED:
                    self._memory.keep(name, busy=None)  # a settle is its own turn's: an earlier one's busy hold is over
                boot = kept.get("booted", 0.0) if event == derivation.SESSION_ENDED else 0.0
                prev = kept.get("session_event")
                if prev and again:
                    heard = SessionEvent(*prev)
                    heard = heard._replace(boot=boot or heard.boot)  # a boot since its first delivery ended it
                else:
                    heard = SessionEvent(event, session, at, rebind, (prev[4] if prev else 0) + 1, waiting, boot)
                self._memory.keep(name, session_event=list(heard), **({"booted": None} if boot else {}))
                if (
                    event == derivation.SESSION_ENDED
                    and self._wakes_by_rule()
                    and (agent := self._feed.task(name, lean=True))
                    and agent["state"] == self._feed.roles.waiting
                ):
                    self._memory.keep(name, lost_answered=heard.seq)  # a slept session's end is no loss: `wake` has it
                if event == derivation.SESSION_DISPATCHED and (
                    why := "no session"
                    if not session
                    else "no feed row"
                    if self._feed.task(name, lean=True) is None
                    else ""
                ):
                    logger.info("task actor: a dispatch of %r to %s was not acted on: %s", session, name, why)
                if event in (derivation.SESSION_SETTLED, derivation.SESSION_ENDED) and self._feed.is_archived(name):
                    self._end_closed(name)  # an archived task has no record to derive: the archive names its lane
                # the board cannot read the task: the next change of it derives the settle
                if event == derivation.SESSION_SETTLED and self._feed.task(name, lean=True) is None:
                    self._unread_settles[name] = list(
                        heard
                    )  # no record to write it on yet: the board's read of it replays it
                else:
                    self._unread_settles.pop(name, None)
                if event == derivation.SESSION_SETTLED:
                    self._arm_run_end(name)
                settled = (
                    event == derivation.SESSION_SETTLED and not waiting
                )  # a waiting holder works on: it closes nothing
                if settled or event == derivation.SESSION_ENDED:
                    self.restarts_asked()  # one asked of a busy holder is due; queued ahead of the settle's own answer
                self._touch_session(name, Trigger.ON_IDLE, event, settled=settled)

    def _touch_session(self: TaskActor, name: str, trigger: Trigger, reason: str, settled: bool) -> None:
        """Touch `name` for a session event; a settle (`settled`) of a parked task keeps what it still awaits."""
        read = self._feed.task(name, lean=True)
        # a working task's settle holds its wait in `settle_of`; a parked one has no idle row to hold it
        parked = settled and read is not None and read["state"] == self._feed.roles.attention
        if parked and (awaited := self._awaits(read, lenses=False)):
            self._memory.keep(name, awaited=awaited)
        self.touch([TaskTouched(name, trigger, reason)])

    def _session_row(self: TaskActor, fact: str, agent: dict[str, Any], evidence: Any) -> None:
        """Carry out the stay row `fact` holds for `agent` on `evidence`, once for that evidence: one the board refused as
        locked, or a holder too busy to be nudged, is carried out again by the next derivation. A row that runs a hook
        (a nudge, a resume, the end of a session) does so on a notifier thread, after the lock is released."""
        name = agent["id"]
        if fact == "session_lost":
            self._queue(name, lambda: self._answer_lost(name))
            return
        visit = (agent["state"], derivation.entered(agent))
        sent = (evidence, visit) if fact == "session_open" else evidence  # each visit owes its own cleanup
        if not self._sent_row(name, fact, sent):
            return
        if fact == "session_ended":
            if (heard := self._session_of(name)) is not None:
                self._end_lease(name, heard.session, replaced=heard.event == derivation.SESSION_REPLACED)
        elif fact == "session_pinned":
            if not self._pin(name, *evidence[:2]):
                self._unsend_row(name, fact)
        elif fact == "session_open":
            self._queue(name, lambda: self._close_open(name, visit))
        elif fact == "settled_idle":
            self._queue(name, lambda: self._answer_settle(name, evidence, visit))

    def _answer_lost(self: TaskActor, name: str) -> None:
        with self._lock:
            agent = self._feed.task(name, lean=True)
            lost = derivation.lost_of(self._port, agent) if agent is not None else None
        if lost is not None and lost.spent is None:
            self._resume_lost(name, lost)

    def _close_open(self: TaskActor, name: str, visit: tuple[str, float]) -> None:
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is not None and (agent["state"], derivation.entered(agent)) != visit:
                return  # queued behind a hook of a visit the task has left: what it owes now is not that visit's
            self._memory.keep(
                name, resumes=None, restarted=None, restart=None, revive=None, nudged=None, release_due=None
            )
        self._stop_unpicked(name)
        self._end_closed(name)

    def _answer_settle(self: TaskActor, name: str, evidence: derivation.IdleAnswer, visit: tuple[str, float]) -> None:
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or (agent["state"], derivation.entered(agent)) != visit:
                self._unsend_row(name, "settled_idle")
                return  # queued behind a hook of an earlier visit: that visit's settle is not this one's
            if self.answered_since(name, evidence.at):
                return  # the nudge this settle queued behind came back after it: the Stop hook's second turn is answered
            if (held := derivation.settled_idle(self._port, agent)) is None:
                self._unsend_row(name, "settled_idle")
                return  # it stopped qualifying while queued
            idle: derivation.IdleAnswer = held[0]  # its wake counts at the progress the task has now
            before = self._memory.of(name).get("settle_answered")
            # before the wake counts: its count is no second settle
            self._memory.keep(name, settle_answered=[idle.seq, idle.at])
        answered = self._answer_idle(name, idle)
        if not answered:
            with self._lock:
                self._memory.keep(name, settle_answered=before)
                self._unsend_row(name, "settled_idle")  # busy: the settle is answered again once it is not

    def _settle_busy(self: TaskActor, data: dict[str, Any]) -> None:
        name = data["id"]
        if not self._memory.has(name, "busy"):
            return
        if data.get("machine") != HARNESS_MACHINE:
            self._settle_busy_hold(name)
        elif (data.get("agent") or {}).get("state") == "active":  # the session works again, so a settle will follow
            self._memory.keep(name, busy=None)

    def _settle_busy_hold(self: TaskActor, name: str) -> None:
        if self._memory.has(name, "busy"):
            self._memory.keep(name, busy=None)
            self._touch_session(name, Trigger.ON_SUBSTATE_CHANGE, "holder no longer busy", settled=True)

    def _arm_run_end(self: TaskActor, name: str) -> bool:
        """Whether `name`'s delivery run may still be running; if so, derive it again once none can be: a lost finish is
        no event."""
        delivery = self._feed.delivery_phase
        placed = self._feed.machine_task(delivery, name) if delivery else None
        if placed and (left := _run_left(placed, self._wall())):
            self._owe(name, "run end", lambda: self._end_run(name), left)
            return True
        return False

    def _commit_unpushed(self: TaskActor, name: str) -> bool:
        """Whether `name`'s newest finished delivery run left a commit it never pushed, as when it goes red between the
        two."""
        delivery = self._feed.delivery_phase
        placed = self._feed.machine_task(delivery, name) if delivery else None
        for step in reversed((placed or {}).get("trail") or ()):
            if step["event"] == "DELIVER_FINISHED":
                return bool((step.get("data") or {}).get("unpushed"))
        return False

    def _end_run(self: TaskActor, name: str) -> None:
        with self._lock:
            self._touch_awaited(name)

    def _touch_awaited(self: TaskActor, name: str) -> None:
        """Touch `name`, whose awaited event may have ended: a settle the wait held is read again as its holder's settle."""
        seen = self._session_of(name)
        held = seen is not None and seen.event == derivation.SESSION_SETTLED and not seen.waiting
        self._touch_session(name, Trigger.ON_SUBSTATE_CHANGE, "an awaited event moved", settled=held)
