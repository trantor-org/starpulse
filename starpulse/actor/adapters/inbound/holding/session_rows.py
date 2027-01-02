"""Harness events and the session rows they land on a task."""

from contextlib import nullcontext
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.shared import _RETRY, _run_left, logger
from starpulse.actor.model import TaskTouched, Trigger, derivation, session_memory
from starpulse.actor.model.effects import TELL_HOLDER, effects_of
from starpulse.actor.model.move_rules import session_field
from starpulse.actor.model.session_memory import BLOCKED_STOPS, ROW_EVENTS, STARTED
from starpulse.board.model import start_criteria
from starpulse.contracts.values.task_values import AskCase, LiftName
from starpulse.event_log.asks import prompted, usage_limits
from starpulse.event_log.metrics import sieve
from starpulse.history.model.liveness import HARNESS
lazy from starpulse.sessions.identity import conversation, holds

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

_LANE_ENTERED = "LANE_ENTERED"  # the board moved the task into `lane`: not a harness event, the follower's other source
_HOST_BOOTED = "HOST_BOOTED"  # the host booted at `at`: the task's session was lost to it, no fault of the task's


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
        # read without the lock so the many events that change nothing never queue behind it
        if session_memory.unheard(self._memory.of(name), event, at):
            sieve.count("harness", "unheard", sieve.DROPPED)
            return
        sieve.count("harness", "unheard", sieve.KEPT)
        if event == derivation.SESSION_ENDED and self._state is not None:  # no later report of it is of its prompt
            prompted.ended(self._state, name, session or self._holder(name), at)
        with self._lock, self._memory.batched():
            kept = self._memory.of(name)
            # A late start of the session a policy's replacement stopped answers nothing while that start is owed. A
            # replacement that reopens it runs under the same id, so only a session no longer running is ignored.
            owed_for = (kept.get("policy_start") or {}).get("holder")
            if (
                event == STARTED
                and kept.get("slept") == owed_for
                and self._slept(name, session)
                and self._session_gone(session)
            ):
                return
            move = session_memory.moved(kept, event, at, blocked=blocked)
            if move is None:
                return
            if (turn := move.looped) is not None:
                self._queue(name, lambda: self._stop_looped(name, turn))
            if event == STARTED:  # a session began or took a prompt: the harness event a resume waits for
                self._sent(name)  # its slot stays held until the board counts it
                owed = self._retries.owed.pop(name, None)  # before the withdrawal, which leaves a start still owed
                self._stop_waiting(name, started=True)  # its process runs: no start waits
                if self._state is not None:
                    usage_limits.settle(self._state, name, at)
                self._deadlines.cancel(_RETRY + name)  # the start a retry waits to send came
                if owed:
                    self._queue(name, lambda: self._send_handed(name))  # handed lines it owed, the start did not carry
                if kept.get("answer_due"):  # asked again after the bound: the transcript may not show its prompt yet
                    self._retry_later(name, partial(self._submit_answer, name))
            self._memory.keep(name, **move.changes)
            if event == STARTED and self._slept(name, session):
                self._memory.keep(name, slept=None)  # at work again: its next end is its own
            if event == STARTED and self._memory.of(name).get("passed_over"):
                self._memory.keep(name, passed_over=None)  # it heard the lines its release left unsent
            if move.works and not kept.get("question_turn"):  # the turn on the board's own question is no work on it
                self._lift_start_ask(name)
        if event == derivation.SESSION_ENDED:
            holder = self._holder(name) if session else ""
            if not holder or holds(holder, session, self._feed.continuation(name)):
                self._give_back(name)
                if self._state is not None and prompted.of(self._state, name):
                    self.queued(name, partial(self._send_handed, name))  # it ran no prompt a report told of

    def _slept(self: TaskActor, name: str, session: str) -> bool:
        """Whether `session` is the one a sleep of `name` stops."""
        slept = self._memory.of(name).get("slept")
        return bool(slept and session) and holds(slept, session, self._feed.continuation(name))

    def _lift_start_ask(self: TaskActor, name: str) -> None:
        """Clear the mark of a start that failed, now that the task's holder is at work: it needs no operator answer, and
        a task parked on it returns to In Progress. A mark or ask that replaced it is kept. The lift stays owed until it
        lands, so each derive tries again one that a raced or locked save dropped, and is owed no longer once the task
        has no such park for work to lift."""
        if not self._memory.of(name).get("start_ask"):
            return
        agent = self._feed.task(name, lean=True)
        attention, working = self._feed.roles.attention, self._feed.roles.working
        if (
            agent is None
            or working is None
            or agent["state"] != attention
            or LiftName.WORK not in derivation.lifted_by(agent)
        ):
            self._memory.keep(name, lift_owed=None)  # a later park is lifted only by work heard after it
            return
        self._memory.keep(name, lift_owed=True)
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
        self._memory.keep(name, start_ask=None, lift_owed=None)

    def _stop_looped(self: TaskActor, name: str, turn: int) -> None:
        """A turn's Stop hook blocked more than `BLOCKED_STOPS` times in a row: the task, if still In Progress, goes to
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
                f"its Stop hook blocked the turn more than {BLOCKED_STOPS} times in a row",
                "is stuck on a blocking Stop hook",
                case=AskCase.HOOK_BLOCKED,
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
        it names one. Every harness event moves the session's bookkeeping (awake, quiet, turns); a lane entered is
        `lane_entered`'s; the host's boot is no fault of the lost session's. A settle, an end and a dispatch become
        the task's newest session event, and the task is touched: the row its facts choose carries it out."""
        stamped, at = at is not None, self._wall() if at is None else at
        if event == _LANE_ENTERED:
            self.lane_entered(name, lane)
            return
        if event == _HOST_BOOTED:
            with self._lock:
                self._memory.keep(name, **session_memory.booted(at))
            return
        if event in (STARTED, derivation.SESSION_SETTLED) and session:  # a settle too: a model switch moves a turn on
            self._adopt_started(name, session)
        again = False  # the feed delivers it again
        if stamped and event in ROW_EVENTS:  # only a row event is told from its repeat: no other takes the lock here
            with self._lock:
                again = session_memory.repeated(self._memory.of(name), event, session, at, rebind)
        # A settle closes the turn and becomes the session event under one hold, so no derivation reads it half kept.
        with self._lock if event == derivation.SESSION_SETTLED else nullcontext():
            if event != derivation.SESSION_REPLACED and not again:  # its first delivery counted
                self.session_moved(name, event, at, session, blocked)
            if event == STARTED:
                self._resend_policy(name)
            if event not in ROW_EVENTS or not record:
                return
            with self._lock, self._memory.batched():
                ended = event == derivation.SESSION_ENDED
                slept = ended and self._slept(name, session)  # heard after the wake, the task no longer waits
                asleep = slept or bool(
                    ended and (agent := self._feed.task(name, lean=True)) and agent["state"] == self._feed.roles.waiting
                )
                changes = session_memory.recorded(
                    self._memory.of(name),
                    event,
                    session,
                    at,
                    rebind=rebind,
                    waiting=waiting,
                    again=again,
                    asleep=asleep,
                )
                self._memory.keep(name, **changes, **({"slept": None} if slept else {}))
                if event == derivation.SESSION_DISPATCHED and (
                    why := "no session"
                    if not session
                    else "no feed row"
                    if self._feed.task(name, lean=True) is None
                    else ""
                ):
                    logger.info("task actor: a dispatch of %r to %s was not acted on: %s", session, name, why)
                # the board cannot read the task: the next change of it derives the settle
                if event == derivation.SESSION_SETTLED and self._feed.task(name, lean=True) is None:
                    # no record to write it on yet: the board's read of it replays it
                    self._unread_settles[name] = changes["session_event"]
                else:
                    self._unread_settles.pop(name, None)
                if event == derivation.SESSION_SETTLED:
                    self._arm_run_end(name)
                settled = (
                    event == derivation.SESSION_SETTLED and not waiting
                )  # a waiting holder works on: it closes nothing
                if settled or event == derivation.SESSION_ENDED:
                    self.restarts_asked()  # one asked of a busy holder is due; queued ahead of the settle's own answer
                if settled:  # ahead too: a line the settle's answer sends must find the holder already stopped
                    self._queue(name, partial(self._leave_spent, name))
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
        (a nudge, a resume) does so on a notifier thread, after the lock is released."""
        name = agent["id"]
        field = session_field(fact)
        if field == "lost_session":
            self._queue(name, lambda: self._answer_lost(name))
            return
        visit = (agent["state"], derivation.entered(agent))
        sent = (evidence, visit) if field == "open_session" else evidence  # each visit owes its own cleanup
        if not self._sent_row(name, field, sent):
            return
        if field == "ended_session":
            if (heard := self._session_of(name)) is not None:
                self._end_lease(name, heard.session)
        elif field == "dispatch_held":
            if not self._pin(name, *evidence[:2]):
                self._unsend_row(name, field)
        elif field == "open_session":
            self._queue(name, lambda: self._close_open(name, visit))
        elif field == "idle_settle":
            self._queue(name, lambda: self._answer_settle(name, evidence, visit))

    def _answer_lost(self: TaskActor, name: str) -> None:
        with self._lock:
            agent = self._feed.task(name, lean=True)
            lost = derivation.lost_of(self._port, agent) if agent is not None else None
        # asked before the resume marks anything: a loss no rule answers is left as it was found
        if lost is None or lost.spent is not None:
            return
        answering = self._memory.has(name, "revive")  # the resume that delivers an answer is the `answer` rule's
        if lost.owed or self._has_due(name, "answer" if answering else "lost", restarts=True):
            self._resume_lost(name, lost)
        elif answering:
            self._unruled_answer(name)

    def _close_open(self: TaskActor, name: str, visit: tuple[str, float]) -> None:
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is not None and (agent["state"], derivation.entered(agent)) != visit:
                return  # queued behind a hook of a visit the task has left: what it owes now is not that visit's
            self._memory.keep(
                name, resumes=None, restarted=None, restart=None, revive=None, nudged=None, release_due=None
            )
        self._stop_unpicked(name)

    def _answer_settle(self: TaskActor, name: str, evidence: derivation.IdleAnswer, visit: tuple[str, float]) -> None:
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or (agent["state"], derivation.entered(agent)) != visit:
                self._unsend_row(name, "idle_settle")
                return  # queued behind a hook of an earlier visit: that visit's settle is not this one's
            if self.answered_since(name, evidence.at):
                return  # the nudge this settle queued behind came back after it: the Stop hook's second turn is answered
            if (held := derivation.idle_settle(self._port, agent)) is None:
                self._unsend_row(name, "idle_settle")
                return  # it stopped qualifying while queued
            idle: derivation.IdleAnswer = held[0]  # its wake counts at the progress the task has now
            before = self._memory.of(name).get("settle_answered")
            # before the wake counts: its count is no second settle
            self._memory.keep(name, settle_answered=[idle.seq, idle.at])
        answered = self._answer_idle(name, idle)
        if not answered:
            with self._lock:
                self._memory.keep(name, settle_answered=before)
                self._unsend_row(name, "idle_settle")  # busy: the settle is answered again once it is not

    def _settle_busy(self: TaskActor, data: dict[str, Any]) -> None:
        name = data["id"]
        if not self._memory.has(name, "busy"):
            return
        if data.get("machine") != HARNESS:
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
