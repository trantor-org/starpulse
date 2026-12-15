"""Harness events and the session rows they land on a task."""

from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound import task_actor_shared as shared
from starpulse.actor.adapters.inbound.task_actor_shared import _AT_WORK, _RETRY, _STOPPED, _run_left, logger
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.actor.model.derivation import SessionEvent
from starpulse.actor.model.effects import TELL_HOLDER, effects_of
from starpulse.board.adapters.holder_idle import DISPATCHED, HARNESS_MACHINE, STARTED
from starpulse.contracts.signals import QUIETED, trails
from starpulse.harness.model.harness import WOKE

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

#: Blocks of one prompt's Stop hook in a row (a settle the turn resumed from, no prompt between) that park the task.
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


class SessionRowsMixin:
    def _init_session_rows(self) -> None:
        #: When each holder's newest stop or settle happened: an older tool or skill event does not wake it.
        self._quiet: dict[str, float] = {}
        #: Each holder's settles since its last prompt, session start or end: more than one means a Stop hook resumed the turn.
        self._settles: dict[str, int] = {}
        #: Each holder's prompts, session starts and ends so far: a queued blocked-Stop check parks only its own turn.
        self._turns: dict[str, int] = {}
        #: The task whose session settle is deriving it: its answered ask closes a checked task with no pull request left.
        self._settling = ""
        self._session_seq = 0

    def session_moved(self: TaskActor, name: str, event: str, at: float | None = None) -> None:
        """The tail read harness `event`, which happened `at` (now when none), for `name`'s session: it is at work after a
        wake and until it stops, settles or ends. A tool or skill event older than its newest stop, settle or end was
        exported late and wakes nothing. A start answers the task's resume, so the next end is a loss of its own."""
        at = self._wall() if at is None else at
        with self._lock:
            if trails(event, at, self._quiet.get(name)):
                return
            if event in QUIETED or event == derivation.SESSION_ENDED:
                self._quiet[name] = max(at, self._quiet.get(name, at))
            if (
                event == _STOPPED
                and self._end is not None
                and name in self._entered_end
                and name not in self._stop_ends
            ):
                self._stop_ends.add(name)  # the session an end kept busy stopped: the end is its turn's, as a settle is
                self._queue(name, lambda: self._end_closed(name))
            if event in WOKE and self._memory.has(name, "slot_wanted"):
                self._memory.keep(name, slot_wanted=None)  # a holder seen working waits for no slot
            if event != DISPATCHED:  # a session sent to the task says nothing of the one at work
                (self._at_work.add if event in _AT_WORK else self._at_work.discard)(name)
            if event in _AT_WORK:
                self._lift_start_ask(name)
            self._follow_turn(name, event)
            if event in _PROMPTED:
                self._settles.pop(name, None)
                self._turns[name] = self._turns.get(name, 0) + 1
            elif event == _SETTLED:
                self._settles[name] = self._settles.get(name, 0) + 1
                if self._settles[name] > _BLOCKED_STOPS:
                    self._settles.pop(name)
                    turn = self._turns.get(name, 0)
                    self._queue(name, lambda: self._stop_looped(name, turn))
            if event == STARTED:  # a session began or took a prompt: the harness event a resume waits for
                self._memory.keep(name, resumed=None, release_due=None, revive=None, restarting=None, stuck=None)
                self._stop_waiting(name)  # its process runs: no start waits
                self._deadlines.cancel(_RETRY + name)  # the start a retry waits to send came
                self._retrying.pop(name, None)

    def _lift_start_ask(self: TaskActor, name: str) -> None:
        """Clear the ask of a start that failed, now that the task's holder is at work: it needs no operator answer, and
        a task parked on it returns to In Progress. An ask that replaced it is kept."""
        if name not in self._start_asked or not (asked := self._memory.of(name).get("start_ask")):
            return
        agent = self._feed.task(name, lean=True)
        attention, working = self._feed.roles.attention, self._feed.roles.working
        if (
            agent is None
            or working is None
            or agent["state"] not in (attention, working)
            or derivation.question(agent) != asked
        ):
            return
        cleared: dict[str, Any] = {"ask": None}
        comment = "The start that failed no longer matters: its holder is at work."
        if agent["state"] == working:
            written = self._apply(name, cleared, comment)
            if not written.ok:  # the holder's next step tries again
                logger.warning("task actor: the start ask of %s was not cleared: %s", name, written.output)
                return
        elif not (event := self._event_into(attention, working, "RESUME")) or not self._write(
            name,
            working,
            comment,
            self._clock(),
            agent["state"],
            cleared,
            effects=[e for e in effects_of(self._feed.roles, agent["state"], "", working) if e != TELL_HOLDER],
            event=event,
            lifts_ask=True,
        ):
            return
        self._start_asked.discard(name)
        self._memory.keep(name, start_ask=None)

    def _follow_turn(self: TaskActor, name: str, event: str) -> None:
        # opens or closes the turn; the settle or end that closes one derives its task itself, and a dispatch is no work
        if event in _TURN_OVER:
            self._turns_open.discard(name)
        elif event in _AT_WORK:
            self._turns_open.add(name)

    def _stop_looped(self: TaskActor, name: str, turn: int) -> None:
        """A turn's Stop hook blocked `_BLOCKED_STOPS` times with no prompt between: the task, if still In Progress, goes to
        Needs attention, as the session cannot end the turn the hook keeps resuming. A prompt since the count was met began
        another turn, which the blocked ones do not park."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or agent["state"] != self._feed.roles.working or self._turns.get(name, 0) != turn:
                return
            # its turn never ends, so the park waits for none, and no work of that turn lifts it out again
            self._memory.keep(name, stuck=True)
            self._fail_start(
                name,
                f"its Stop hook blocked the turn {_BLOCKED_STOPS} times in a row",
                "is stuck on a blocking Stop hook",
                ask="Which hook blocks, and how do you clear it?",
            )

    def gone_holder(self: TaskActor, name: str) -> str:
        """The session `name`'s assignee names when its process no longer runs, else empty (a person's name included): `follow_holder_idle` ends it at
        the start, as no exit watch saw a holder that died while the actor was down."""
        holder = str((self._read(name) or {}).get("assignee") or "")
        return holder if holder and self._session_gone(holder) else ""

    def _adopt_started(self: TaskActor, name: str, session: str) -> None:
        """Pin `session`, which started or took a prompt for `name`, as its holder when the task holds no running session:
        the session a resume started holds the task from its own start, whatever became of the start's answer or its
        dispatch. A running holder keeps the task, and only a lane that keeps a session takes one."""
        roles = self._feed.roles
        with self._lock:  # held across the pin, so a dispatch pinned meanwhile is not written over
            agent = self._feed.task(name, lean=True)
            if agent is None or agent["state"] not in (roles.working, roles.attention, roles.review):
                return
            holder = self._holder(name)
            if holder == session or self._session_gone(session) or holder and self._port.alive(name) is not False:
                return
            logger.info("task actor: %s holds no running session, so %s, which started for it, takes it", name, session)
            self._pin(
                name, session, "pin", again=lambda: self._adopt_started(name, session)
            )  # a held-up write is retried

    @staticmethod
    def _start_bound() -> float:
        return shared._START_BOUND_S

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
    ) -> None:
        """The harness follower's one callback: `event` happened to the task `name` at `at` (now when none), to `session` when
        it names one. Every harness event moves the session's bookkeeping (awake, quiet, turns); a lane entered ends the
        session of a closed lane; the host's boot is no fault of the lost session's. A settle, an end and a dispatch become
        the task's newest session event, and the task is touched: the row its facts choose carries it out."""
        at = self._wall() if at is None else at
        if event == _LANE_ENTERED:
            self.lane_entered(name, lane)
            return
        if event == _HOST_BOOTED:
            with self._lock:
                self._booted[name] = at
            return
        if event == STARTED and session:
            self._adopt_started(name, session)
        if event != derivation.SESSION_REPLACED:
            self.session_moved(name, event, at)
        if event not in _ROW_EVENTS or not record:
            return
        if event == derivation.SESSION_SETTLED and not waiting:
            self._apply_unseen_merge(name)  # the derivation below then reads the merge, and no park follows
        with self._lock:
            self._session_seq += 1
            if event == derivation.SESSION_SETTLED:
                self._memory.keep(name, busy=None)  # a settle is its own turn's: an earlier one's busy hold is over
            boot = self._booted.pop(name, 0.0) if event == derivation.SESSION_ENDED else 0.0
            self._sessions[name] = SessionEvent(event, session, at, rebind, self._session_seq, waiting, boot)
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
            if event == derivation.SESSION_SETTLED and self._feed.task(name, lean=True) is None:
                self._unread_settles.add(
                    name
                )  # the board cannot read the task: the next change of it derives the settle
            else:
                self._unread_settles.discard(name)
            if event == derivation.SESSION_SETTLED:
                self._arm_run_end(name)
            settled = (
                event == derivation.SESSION_SETTLED and not waiting
            )  # a waiting holder works on: it closes nothing
            self._touch_session(name, Trigger.ON_IDLE, event, settled=settled)

    def _touch_session(self: TaskActor, name: str, trigger: Trigger, reason: str, settled: bool) -> None:
        """Touch `name` for a session event, as its holder's settle when `settled`, the holder is not awake and nothing is
        in flight: a lens keeps the session busy until it ends, and a settle the holder woke after closes nothing."""
        read = self._feed.task(name, lean=True)
        # a working task's settle holds its wait in `settle_of`; a parked one has no idle row to hold it
        parked = settled and read is not None and read["state"] == self._feed.roles.attention
        if parked and (awaited := self._awaits(read, lenses=False)):
            self._memory.keep(name, awaited=awaited)
        settled = settled and not self._woke(name) and (read is None or not self._awaits(read))
        self._settling = name if settled else ""
        try:
            self.touch([TaskTouched(name, trigger, reason)])
        finally:
            self._settling = ""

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
        if self._session_sent.get((name, fact)) == sent:
            return
        self._session_sent[name, fact] = sent
        if fact == "session_ended":
            self._end_lease(name, self._sessions[name].session)
        elif fact == "session_pinned":
            if not self._pin(name, *evidence[:2]):
                self._session_sent.pop((name, fact))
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

    def _answer_settle(self: TaskActor, name: str, evidence: tuple[Any, ...], visit: tuple[str, float]) -> None:
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or (agent["state"], derivation.entered(agent)) != visit:
                self._session_sent.pop((name, "settled_idle"), None)
                return  # queued behind a hook of an earlier visit: that visit's settle is not this one's
            if self.answered_since(name, evidence[4]):
                return  # the nudge this settle queued behind came back after it: the Stop hook's second turn is answered
            if (held := derivation.settled_idle(self._port, agent)) is None:
                self._session_sent.pop((name, "settled_idle"), None)
                return  # it stopped qualifying while queued
            evidence = held[0]  # the nudge and its count are for the progress the task has now
            before = self._settle_answered.get(name)
            self._settle_answered[name] = (
                evidence[0],
                evidence[4],
            )  # before the nudge counts: its count is no second settle
        nudged = self._nudge_idle(name, evidence[1], evidence[2], evidence[3])
        if not nudged:
            with self._lock:
                if before is None:
                    self._settle_answered.pop(name, None)
                else:
                    self._settle_answered[name] = before
                self._session_sent.pop(
                    (name, "settled_idle"), None
                )  # busy: the settle is answered again once it is not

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

    def _arm_run_end(self: TaskActor, name: str) -> None:
        """Read `name`'s held settle again when its delivery run can no longer be running: a lost finish is no event."""
        delivery = self._feed.delivery_phase
        placed = self._feed.machine_task(delivery, name) if delivery else None
        if placed and (left := _run_left(placed, self._wall())):
            self._retry_after(left, self._end_run, name)

    def _end_run(self: TaskActor, name: str) -> None:
        with self._lock:
            self._touch_awaited(name)

    def _touch_awaited(self: TaskActor, name: str) -> None:
        """Touch `name`, whose awaited event may have ended: a settle the wait held is read again as its holder's settle."""
        seen = self._sessions.get(name)
        held = seen is not None and seen.event == derivation.SESSION_SETTLED and not seen.waiting
        self._touch_session(name, Trigger.ON_SUBSTATE_CHANGE, "an awaited event moved", settled=held)
