"""Room and launches: admission, policy starts, usage limits and the queue of tasks waiting for room."""

import re
from collections.abc import Callable, Collection, Mapping
from contextlib import nullcontext
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.shared import (
    _ASK,
    _LAUNCH,
    _LIMIT,
    _OWED,
    _PAUSED,
    _RETRY,
    _ROOM,
    _STARTED,
    _WINDOW,
    BLOCKED,
    logger,
)
from starpulse.actor.adapters.inbound.starting.owner import waits_on_its_sender
from starpulse.actor.application.commands.policy_actions import SILENCE_RECORDED
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.actor.model.effects import TELL_HOLDER, effects_of
from starpulse.board.model.writes import Raced, locked
from starpulse.contracts.sessions.account_pick import Kept, OutWarning, Unopened
from starpulse.contracts.tasks import operator_ask
from starpulse.contracts.values.state_values import Role
from starpulse.contracts.values.store_values import Dimension
from starpulse.contracts.values.task_values import LiftName
from starpulse.event_log.asks import start_requests, usage_limits
from starpulse.event_log.log import lane_events
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.sessions import planned_stops
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.state.kept import keep_entry, load_map
from starpulse.history.model.liveness import HARNESS

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
    from starpulse.event_log.log.event_log import Entry
    from starpulse.pulls.model.hooks import Said
lazy from starpulse.contracts.tasks.operator_ask import unasked
lazy from starpulse.sessions.capacity import HEADROOM
lazy from starpulse.sessions.identity import conversation
lazy from starpulse.sessions.ports.session import SessionRefused

_POLICY = "policy"  # a policy's `launch` asked for a session: the actor starts it
_PICK = "pick"  # the scheduler picked a task: the actor starts its session
_KEPT = (_LAUNCH, _POLICY, _PICK, _LIMIT, _ASK)  # the starts that wait in the log until sent
_GIVEN_UP = "given up before a session started"


def _past_slots(row: dict[str, Any], refused: tuple[str, str]) -> bool:
    """Whether the waiting start `row` is a scheduler pick the open session slots do not reach."""
    return row["verb"] == _PICK and refused[0] == Dimension.SESSIONS


def _clock_label(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().strftime("%a %H:%M %Z")


#: The map of the `state` bucket keeping when each operator window that holds a stop ends, for the next start.
_WINDOWS = "task-actor.windows"


class StartMixin:
    def _init_start(self, alive: Callable[[str], bool]) -> None:
        self._alive = alive
        self._held_stops: dict[str, float] = {}  # the stops the policy passes now running found held, by task
        self._planned: dict[str, float | None] = {}  # each planned stop as last kept

    def _room(
        self: TaskActor,
        name: str,
        verb: str,
        slot: bool = True,
        keep: bool = False,
        reserve: bool = False,
        at_once: bool = False,
    ) -> bool | None:
        """Whether Sessions has room for the process `name`'s `verb` start runs; `slot` is whether it counts against the
        session cap. A refused one waits, and `capacity_changed` sends it once room frees. `reserve` holds an admitted
        one's slot until the board counts it, so the next check does not admit another into the same slot. `at_once` is
        a start asked for by hand or for a task already In Progress: only want of a Claude account holds it. None: the store did not answer, and
        the start is tried again."""
        self._warn_out(name, verb)
        try:
            admitted = (
                self._capacity is None
                or self._state is None
                or self._capacity.admit(name, verb, slot, keep, reserve, at_once)
            )
        except Exception as error:
            if not isinstance(error, Unavailable) and not locked(str(error)):
                raise
            # a busy store or an unreachable bucket is no fault of the task: raised, it would park the task
            logger.warning("task actor: %s's %s start is tried again: %s", name, verb, error)
            self._blocked(name, True)
            self._owe(name, "send", lambda: self._send(name, verb))
            return None
        if admitted:
            self._blocked(name, False)
            with self._lock:  # a memory write replaces the task's whole record
                self._memory.keep(name, slot_wanted=None)
            return True
        self._blocked(name, True)
        self._await_headroom(start_requests.waiting(self._state)[name]["dimension"])
        # the card draws "waiting for room" from its own read; a working holder waits for none. A session that ended
        working = self._woke(name)
        with self._lock:
            self._memory.keep(name, slot_wanted=None if working else True)
        # queued: a release is judged under the lock, mid-derivation
        self.queued(name, partial(self._tell_kept, name, verb))
        return False

    def _room_in(self: TaskActor, name: str, verb: str, lane: str | None) -> bool | None:
        """`_room` for a start of a task standing in `lane`, kept until sent: one in the operator's lanes takes no slot,
        and one asked for by hand or of a task In Progress waits only for an account."""
        roles = self._feed.roles
        slot = lane not in (roles.attention, roles.review)
        return self._room(name, verb, slot=slot, keep=True, at_once=verb == _ASK or lane == roles.working)

    @staticmethod
    def _blocked(name: str, on: bool) -> None:
        """Note, for the call that waits to see it, that Sessions refused `name`'s start (`on`) or took it."""
        if (blocked := BLOCKED.get()) is not None:
            (blocked.add if on else blocked.discard)(name)

    def _await_headroom(self: TaskActor, dimension: str) -> None:
        """No event says CPU or memory freed, and a harness pause can run out with no write, so a start refused for either
        is tried again once the start bound passes."""
        paused = dimension == "accounts" and self._capacity is not None and self._capacity.pause_kept()
        if (dimension in HEADROOM or paused) and not self._room_armed:
            self._room_armed = True
            self._deadlines.arm(_ROOM, self._wall() + self._limits.attach_s)

    def _unreserve(self: TaskActor, name: str) -> None:
        self._memory.keep(name, admitted=None)
        if self._capacity is not None:
            self._capacity.release(name)

    def _sent(self: TaskActor, name: str) -> None:
        if self._capacity is not None:
            self._capacity.sent(name)

    def _give_back(self: TaskActor, name: str) -> None:
        """Free the slot a sent start of `name` holds, and try the starts waiting for one."""
        if self._capacity is not None and self._capacity.release(name):
            self.capacity_changed()

    def _stop_waiting(
        self: TaskActor, name: str, seen: str | None = "", *, started: bool = False, held: bool = False
    ) -> None:
        """Withdraw `name`'s waiting start. With no retry owed its runs end (`_end_unmade`), `started` when the caller
        heard its session start, unless it is still `held` up, as a pick dropped for want of a slot is."""
        with self._lock:
            if seen is not None and not held and name not in self._retries.owed:
                self._end_unmade(name, started)
        try:
            if self._capacity is not None:
                self._capacity.withdraw(name, seen)
            elif self._state is not None:
                start_requests.stop_waiting(self._state, name, seen)
            with self._lock:  # a memory write replaces the task's whole record
                self._memory.keep(name, slot_wanted=None)
            if self._memory.has(name, "paused") and not self._pending(name):
                self._end_paused(name)
        except Exception as error:  # the next change of room finds the start no longer needed and takes it back
            logger.warning("task actor: the waiting start of %s was not withdrawn: %s", name, error)

    def _picked_in(self: TaskActor, name: str, lane: str) -> bool:
        row = None if self._state is None else start_requests.waiting(self._state).get(name)
        return row is not None and row["verb"] == _PICK and lane == self._feed.roles.ready

    def _asked_since(self: TaskActor, name: str, at: float) -> bool:
        row = None if self._state is None else start_requests.waiting_of(self._state, name)
        return row is not None and row["verb"] == _ASK and row["at"] >= at

    def _stop_unpicked(self: TaskActor, name: str) -> None:
        """Withdraw the start waiting for `name` unless its own sender judges it: a picked task is Ready, so the end or
        settle of its earlier session is no reason to drop the pick (`_send_pick` takes it back when it cannot start), nor
        is it to drop the move of a session stopped on its usage limit (`_send_limit`)."""
        verb = self._waiting_verb(name)
        if verb not in (_PICK, _ASK, _LIMIT):  # an asked start is sent before the end of an earlier session matters
            self._stop_waiting(name, verb)  # a pick kept since that read is the scheduler's

    def _session_live(self: TaskActor, name: str, since: float = 0.0) -> bool:
        """Whether `name`'s session moved after `since` and has not ended."""
        placed = self._feed.machine_task(HARNESS, name)
        return placed is not None and placed["state"] != "ended" and placed["active"] > since

    def _waiting_verb(self: TaskActor, name: str) -> str | None:
        return None if self._state is None else start_requests.waiting(self._state).get(name, {}).get("verb")

    def capacity_changed(self: TaskActor) -> None:
        """Room may have freed: try again each waiting start that now has room or is already answered, the one refused
        first first. The rest are told apart here, so a change reads the waiting starts once, not once for each. Each
        paused task is judged again, as the change may have ended its pause."""
        for name in list(self._paused_tasks):
            self.queued(name, partial(self._judge_paused_again, name))
        if self._capacity is None or self._state is None:
            return
        waiting = start_requests.waiting(self._state)
        refused = self._capacity.refusals(waiting)
        for name, row in sorted(waiting.items(), key=lambda item: item[1]["at"]):
            judged = row["verb"] == _ASK or waits_on_its_sender(row)
            past = name in refused and _past_slots(row, refused[name])
            if name in refused and not (judged or past or self._resume_answered(name, row)):
                self._hold_start(name, row, refused[name][0])
                continue
            with self._hooks.lock:
                if name in self._hooks.checking:
                    continue  # the queued check reads the start as it is when it runs
                self._hooks.checking.add(name)
            self._queue(name, partial(self._start_waiting, name))

    def _hold_start(self: TaskActor, name: str, row: dict[str, Any], dimension: str) -> None:
        self._await_headroom(dimension)
        if self._capacity is None:
            return
        # each written only on a change: a write of a waiting start calls `capacity_changed` again
        self._capacity.restamp(name)
        self._warn_out(name, row["verb"], row)  # a pick first judged here was never asked room for
        if row["verb"] == _PICK and row["dimension"] != dimension:
            self._capacity.hold(name, dimension)
        if dimension == "accounts":  # its account may have run out, or the board begun to pause, since it was refused
            self.queued(name, partial(self._tell_kept, name, row["verb"]))

    def _resume_answered(self: TaskActor, name: str, row: dict[str, Any]) -> bool:
        """Whether a session since answered the resume waiting as `row`."""
        return row["verb"] in ("resume", "revive") and self._session_live(name, row["at"])

    def _start_waiting(self: TaskActor, name: str) -> None:
        """Run the path that wanted `name`'s waiting start, which derives again whether it is still needed."""
        with self._hooks.lock:
            self._hooks.checking.discard(name)  # a change from here on queues another check
        if self._capacity is None or self._state is None:
            return
        if (row := start_requests.waiting_of(self._state, name)) is None:
            return  # sent or withdrawn while this call was queued
        if self._resume_answered(name, row):
            with self._lock:
                self._memory.keep(name, resume_held=None)
            self._stop_waiting(name)  # answered already: a session since
            return
        if row["verb"] in _KEPT and name in self._retries.owed:
            return  # its retry sends it
        if row["verb"] == "resume" and not row["dimension"] and not self._released_waiting(name):
            return  # an admitted release: its session is coming up, and the row holds its slot until it starts
        judged = row["verb"] == _ASK or waits_on_its_sender(row)
        if not judged and (refused := self._capacity.refused(name, row["slot"], at_once=row.get("at_once", False))):
            if _past_slots(row, refused):
                if not row.get("unanswered"):
                    start_requests.forget_start(self._state, name)  # nothing launched: no cooldown
                # picks never queue for a slot: the scheduler ranks it afresh, and its next try takes the waiting run
                self._stop_waiting(name, _PICK, held=True)
            else:
                self._hold_start(name, row, refused[0])
            return  # still no room: what waits keeps its place
        blocked: set[str] = set()
        token = BLOCKED.set(blocked)
        try:
            self._send(name, row["verb"])
        finally:
            BLOCKED.reset(token)
        if row["verb"] not in _KEPT and name not in blocked and start_requests.waiting_of(self._state, name) == row:
            self._stop_waiting(name)  # the path sent nothing: the work is gone

    def _send(self: TaskActor, name: str, verb: str) -> None:
        """Run the path that sends `name`'s `verb` start, which derives again whether it is still needed."""
        if verb == "restart":
            self._send_restart(name)
        elif verb == _LAUNCH:
            self._send_launch(name)
        elif verb == _POLICY:
            self._send_policy(name)
        elif verb == _PICK:
            self._send_pick(name)
        elif verb == _LIMIT:
            self._send_limit(name)
        elif verb == _ASK:
            self._send_ask(name)
        elif self._released_waiting(name):
            with self._lock:
                self.touch([TaskTouched(name, Trigger.ON_IDLE, "room")])  # derives the release again, now admitted
        else:  # the resume the room held: sent here, so the waiting start reads whether it sent anything
            with self._lock:
                self._memory.keep(name, lost=True)
            self._answer_lost(name)
            with self._lock:
                self.touch([TaskTouched(name, Trigger.ON_IDLE, "holder lost")])  # a resume spent parks the task

    def _released_waiting(self: TaskActor, name: str) -> bool:
        """Whether `name` is still in Waiting, its release held for room."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
        return agent is not None and agent["state"] == self._feed.roles.waiting

    def _send_launch(self: TaskActor, name: str) -> None:
        """Start a session on an unheld task the operator moved to In Progress, once a Claude account has room for it."""
        if (launch := self._launch) is None:
            return
        with self._lock:
            now = self._feed.task(name, lean=True)
        if now is None or now["state"] != self._feed.roles.working or now.get("frozen") or now["assignee"]:
            self._stop_waiting(name)
            return
        if not self._room(name, _LAUNCH, keep=True, at_once=True):  # waits until sent, so a restart sends it
            return
        if self._attempt(name, lambda: launch(name), lambda: self._send_launch(name)):
            self._stop_waiting(name)

    def close_cut_off_runs(self: TaskActor) -> None:
        """Fail each policy action's run the last stop cut off, but a held one and those this start takes or sends
        again."""
        if self._policy is None:
            return
        waiting = {} if self._state is None or self._session_start is None else start_requests.waiting(self._state)
        held = self._policy.close_cut_off({name for name, row in waiting.items() if row["verb"] == _POLICY})
        for name in held - waiting.keys():  # a resume's retry, which lived in memory, held its run
            self._retry_later(name, lambda: None)  # given up unless a start takes that run within the start bound

    def policy_moment(self: TaskActor, entry: Entry, ack: Callable[[], None] = lambda: None) -> None:
        """A hook point's event touched a task: carry out the actions of the policy bindings it matches, in the task's
        own turn, then `ack` it once the notices they queued have run. Nothing is read to find it, and one not acked
        when the actor stops is carried out again by the next start."""
        policy = self._policy
        if policy is None or not (moment := policy.resolve(entry)):
            if policy is not None:
                policy.give_up(entry)  # one handed again whose task is gone tries nothing it held
            ack()
            return

        def act() -> None:
            try:
                # The task may have moved while this waited its turn or was retried: act on it as it stands now.
                if fresh := policy.resolve(entry):
                    self._held_stops.pop(fresh[0]["id"], None)
                    policy.run(
                        entry,
                        fresh,
                        self.policy_start,
                        self.policy_move,
                        self.policy_sleep,
                        self.policy_wake,
                        self.policy_keeps,
                    )
                    self._plan_stop(fresh[0]["id"])
            except Exception as error:
                if isinstance(error, Raced) or locked(str(error)):
                    raise  # `queued` runs it again, and the ack waits for that
                self._window_again(moment[0]["id"], error)
                logger.exception("task actor: the policy actions of moment %s raised", entry.id)
            policy.give_up(entry)  # the pass is over: a run it held before and did not take again is given up
            # a moment whose actions raised is acked too, or each start would read it again
            self._queue(moment[0]["id"], ack)

        self.queued(moment[0]["id"], act)

    def policy_keeps(
        self: TaskActor, name: str, sessions: Collection[str], wrote: Callable[[float], float | None], stops: bool
    ) -> bool:
        """Whether the operator's last message keeps `name`'s `sessions` from a policy's sleep or stop, which the
        window's end then carries out. `wrote` answers when they last wrote, after the time it is given,
        and `stops` is whether what is held back will stop them."""
        now = self._wall()
        written = wrote(now - derivation.OPERATOR_WINDOW_S)
        with self._lock:
            parked = self._memory.of(name).get("parked_by")
        own = bool(parked) and str(parked[0]).rpartition(":")[2] in sessions
        until = derivation.window_end(written, float(parked[1]) if own else None, now)
        if until is None:
            return False
        if stops:
            self._held_stops[name] = until
        if self._deadlines.due(_WINDOW + name) != until:
            self._deadlines.arm(_WINDOW + name, until)  # first: it holds though the bucket refuses the entry
            if self._state is not None:
                keep_entry(self._state, _WINDOWS, name, until)
        return True

    def _plan_stop(self: TaskActor, name: str) -> None:
        """Keep when the stop the policy pass just run found held on `name`'s sessions is due, None when it held none."""
        at = self._held_stops.pop(name, None)
        if self._state is not None and at != self._planned.get(name):
            planned_stops.keep(self._state, name, at)
            self._planned[name] = at

    def _window_again(self: TaskActor, name: str, error: Exception) -> None:
        """Where `error` is the bucket being away, end `name`'s window early: that finds its held stop and writes it again."""
        if isinstance(error, Unavailable):
            self._deadlines.arm(_WINDOW + name, self._wall() + self._deadlines.retry)

    def _window_ended(self: TaskActor, name: str) -> None:
        """The operator window on `name`'s sessions ended: carry out the stops it held, unless a later message holds
        them again. With no `name`, read the windows a start could not."""
        if not name:
            self._rearm_windows()
            return
        if (policy := self._policy) is None:
            return

        def act() -> None:
            try:
                self._held_stops.pop(name, None)
                policy.carry_out_owed(
                    name, self.policy_start, self.policy_move, self.policy_sleep, self.policy_wake, self.policy_keeps
                )
                self._plan_stop(name)
                if self._state is not None and self._deadlines.due(_WINDOW + name) is None:
                    keep_entry(self._state, _WINDOWS, name, None)
            except Exception as error:
                if isinstance(error, Raced) or locked(str(error)):
                    raise  # `queued` runs it again
                # its entry stays, so the next start carries it out if no retry before does
                self._window_again(name, error)
                logger.exception("task actor: the stops %s's operator window held raised", name)

        self.queued(name, act)

    def _rearm_windows(self: TaskActor) -> None:
        """Arm each operator window the last stop cut off; one that ended while the actor was down fires at once."""
        if self._policy is None or self._state is None:
            return
        try:
            self._planned = {**planned_stops.load(self._state)}
            for name, until in load_map(self._state, _WINDOWS).items():
                self._deadlines.arm(_WINDOW + name, until)
        except Unavailable:
            logger.warning("task actor: the operator windows were not read, and are read again", exc_info=True)
            self._deadlines.arm(_WINDOW, self._wall() + self._deadlines.retry)

    def policy_sleep(self: TaskActor, name: str, holder: str) -> None:
        """A policy's `sleep` is about to stop `holder`: its end is no loss of `name`'s holder, however late it is heard."""
        with self._lock:
            self._memory.keep(name, slept=holder or None)

    def policy_wake(self: TaskActor, name: str, done: Callable[[], None], words: str = "") -> None:
        """A policy's `wake` of `name`: in the working or review lane, its kept session is reused or resumed once. A task
        anywhere else has none to wake. `done` ends the wake: in the review lane only after the holder is told, as no
        restart resends that release; a working one stays owed in the task's memory. The session is told `words`."""
        with self._lock:
            self._memory.keep(name, words=words or None)
        roles = self._feed.roles
        with self._lock:
            agent = self._feed.task(name, lean=True)
            state = None if agent is None else agent["state"]
            if state is not None and state in (roles.working, roles.review):
                self._release_holder(name, state)
        if state == roles.review:
            self.queued(name, done)  # behind the notice queued above
        else:
            done()

    def policy_move(
        self: TaskActor, name: str, source: str, target: str, event: str, wake: bool, said: Said | None = None
    ) -> bool:
        """A policy's board `event` moving `name` from `source` to `target`, made by the one write as any move of the
        actor's is; of these, only a send-back out of Review tells the holder, and with `wake` False no session is told
        of the move. The write carries what `said` gives: a task that keeps its lane gets only the comment, and one
        moved to the attention state gets its stuck mark. Say whether the task moved, or its comment was written."""
        comment, ask, failed = said or ("", None, "")
        if ask and not comment and target == self._feed.roles.attention:
            comment = operator_ask.render(ask)  # as any park with an ask comments it

        with self._lock, nullcontext() if wake else lane_events.quieted():
            if comment and target == source:
                written = self._apply(name, {}, comment, again=lambda: None)
                if written.transient:  # as a move's: the moment stays unacked, and its retry writes again
                    raise Raced(written.output)
                return written.ok
            stuck: dict[str, Any] = {}
            # a start that never came is moot once the holder works; no other failure's mark lifts without an answer
            if comment and target == self._feed.roles.attention:
                lifted_by = [LiftName.WORK] if failed in derivation.START_FAULTS else []
                stuck = {"stuck": {"ask": ask or unasked(comment), "lifted_by": lifted_by}}
            # a failure's park sends nothing back to the holder
            parked = bool(failed) and target == self._feed.roles.attention
            reviewed = self._feed.roles.has(Role.REVIEW, source) and not parked
            if reviewed:  # read as the entry is recorded: the send-back's work floor
                self._memory.keep(name, sent_back=True)
            moved = False
            try:
                moved = self._write(
                    name,
                    target,
                    comment,
                    self._clock(),
                    source,
                    ask_fields=stuck,
                    effects=[
                        e
                        for e in effects_of(self._feed.roles, source, "", target)
                        if (wake and reviewed) or e != TELL_HOLDER
                    ],
                    event=event,
                    again=lambda: None,
                    raise_locked=True,
                )
            finally:  # a refused or raised move sends nothing back
                if reviewed and not moved:
                    self._memory.keep(name, sent_back=None)
            if moved and failed in derivation.START_FAULTS:
                self._started_failed(name, comment)
            return moved

    def policy_start(self: TaskActor, name: str, prompt: str, holder: str = "") -> None:
        """A policy's `launch` for `name`, whose dead `holder` the new session replaces. The ask is kept in the
        task's memory, so a restart sends it, and runs as any start does (`_send_policy`)."""
        with self._lock:
            self._memory.keep(name, policy_start={"prompt": prompt, "holder": holder})
        self._queue(name, lambda: self._send_policy(name))

    def _send_policy(self: TaskActor, name: str) -> None:
        """Start the session a policy asked for once Sessions has room for it; a task in the operator's lanes takes no
        slot, and one In Progress waits only for an account."""
        if (session_start := self._session_start) is None:
            return
        with self._lock:
            now = self._feed.task(name, lean=True)
            memory = self._memory.of(name)
            asked = memory.get("policy_start")
            restarting = self._under_restart(name)
            # a resume sent whose session has not started: a start heard clears the mark, one refused the bound
            coming = not restarting and memory.get("resumed") and self._deadlines.due(_STARTED + name) is not None
        replaces = bool(asked and asked.get("replaces"))
        gone = now is None or not asked or now.get("frozen")
        if not gone and (restarting or coming):
            # the session coming back is replaced once it is here, or started past if it never comes (`_resend_policy`)
            with self._lock:
                self._memory.keep(name, policy_start={**asked, "replaces": True})
            return
        over = replaces and now is not None and self._feed.roles.finished(now["state"])
        if gone or over or (not replaces and self._alive(name)):
            # a live session holds it, else the task left and the start is given up
            if asked:
                with self._lock:  # given up: nothing is left to replace, so its runs end now
                    self._memory.keep(name, policy_start=None)
                self._end_unmade(name, note="nothing to start")
            self._policy_done(name)
            return
        if not self._room_in(name, _POLICY, now["state"]):
            return
        holder = (replaces and now.get("assignee")) or asked["holder"]

        def start() -> None:
            if replaces:
                self._stop_resumed(name, holder)
                # replaced once: a retry finds the new session live, and never stops it for another
                with self._lock:
                    self._memory.keep(name, policy_start={"prompt": asked["prompt"], "holder": holder})
            session_start(name, asked["prompt"], holder)

        with self._caused(name, "policy"):
            started = self._attempt(name, start, lambda: self._send_policy(name), held=start_requests.held_up)
        if started:
            self._policy_done(name)

    def _stop_resumed(self: TaskActor, name: str, holder: str) -> None:
        """Stop the resumed `holder` a policy's new session replaces; its end is no loss of `name`'s holder."""
        if not holder or (sessions := self._session_restarts) is None:
            return
        if running := sessions.running(holder, self._feed.continuation(name)):
            self.policy_sleep(name, holder)
            try:
                sessions.stop(running, replaced=True)
            except SessionRefused:
                with self._lock:  # it runs on, so its later end is a loss
                    self._memory.keep(name, slept=None)
                raise

    def _replacing(self: TaskActor, name: str) -> bool:
        """Whether a policy's start waits to replace the session coming back for `name`."""
        with self._lock:
            return bool((self._memory.of(name).get("policy_start") or {}).get("replaces"))

    def _resend_policy(self: TaskActor, name: str) -> None:
        """Send again a policy's start that waited on a restart of `name`'s session, once that may be over."""
        if self._replacing(name):
            self._queue(name, lambda: self._send_policy(name))

    def limit_stopped(self: TaskActor) -> None:
        """A session stopped on its account's usage limit (`usage_limits`): answer each stop once."""
        if self._state is None:
            return
        for name in sorted(usage_limits.stopped(self._state)):
            self._queue(name, lambda name=name: self._send_limit(name))

    def usage_filled(self: TaskActor) -> None:
        """Posted usage filled an account: each holder whose turn has already ended leaves it if that was its own."""
        for card in self._feed.open_tasks({"assignee"}):
            if card.get("assignee"):
                self.queued(card["id"], partial(self._leave_spent, card["id"]))

    def _leave_spent(self: TaskActor, name: str) -> None:
        """Report `name`'s holder stopped on its account's usage limit once its turn has ended with that account full, as
        a holder that the limit itself stopped is. One with a job of its own still running, as its settle lists it or as
        read of the session, is left: the job's notice wakes it, and that turn's settle judges it again."""
        heard = self._session_of(name)
        if self._state is None or heard is None or heard.event != derivation.SESSION_SETTLED:
            return
        if heard.waiting or self._woke(name):
            return
        with self._lock:
            now = self._feed.task(name, lean=True)
        row = self._limit_stop(name) or {}  # one whose replacement failed is not reported anew
        if now is None or not self._limit_moves(now, row) or not (spent := self._ran_out(name, heard.session)):
            return
        # off the lock: they read transcripts
        if self._background_at(name) is not None or self._helpers_running(heard.session):
            return
        with self._lock:  # a prompt taken during those reads would not take back a stop reported after it
            if self._session_of(name) == heard and not self._woke(name):
                usage_limits.report(self._state, name, *spent)

    def _names_holder(
        self: TaskActor, name: str, row: Mapping[str, Any], agent: Mapping[str, Any] | None
    ) -> bool | None:
        """Whether the usage-limit stop `row` names the session holding `agent`; None when no session holds it."""
        ids = conversation((agent or {}).get("assignee"), self._feed.continuation(name))
        return row["session"] in ids if ids else None

    def _limit_stop(self: TaskActor, name: str) -> dict[str, Any] | None:
        """`name`'s unanswered usage-limit stop while it names the task's holder, which then takes no turn."""
        if self._state is None or (row := usage_limits.stop_of(self._state, name)) is None:
            return None
        with self._lock:
            agent = self._feed.task(name, lean=True)
        return row if self._names_holder(name, row, agent) else None

    def _send_limit(self: TaskActor, name: str) -> None:
        """Answer `name`'s usage-limit stop: while an account has room, one resume, which the starter moves to
        that account; with none, the task waits in place (`capacity_changed` sends it again once an account frees or the
        harness is switched, as a start off Claude needs no account),
        commented once, and the pane is never typed into. A resume refused for want of an account keeps
        the stop for its retry, as does a parked task (`_limit_moves`), whose session is replaced once it is worked
        again, and a resume that failed; a resume made, a finished task or one another session holds settles the stop."""
        if self._idle is None or (state := self._state) is None:
            return
        if self._memory.has(name, "turn_open") and self._limit_stop(name):
            with self._lock:  # the limit ended that turn, so what waited on its end is judged now
                self._memory.keep(name, turn_open=None)
                self.touch([TaskTouched(name, Trigger.ON_IDLE, "usage limit")])
        row = usage_limits.stop_of(state, name)
        with self._lock:
            now = self._feed.task(name, lean=True)
        if row is None:
            self._stop_waiting(name, _LIMIT)  # a start written under another verb is its sender's
            with self._lock:
                self._memory.keep(name, limit_said=None)
            return
        if now is None or self._feed.roles.finished(now["state"]) or self._names_holder(name, row, now) is False:
            self._end_limit(name, state, row)
            return
        if not self._limit_moves(now, row):
            if not row.get("parked"):  # once: a later pass over a kept stop touches no start asked since
                self._end_limit(name, state, row, keep=True)
            return
        ruled = self._has_due(name, "usage_limit")
        if not ruled and not row.get("wake"):  # no rule restarts it, and no wake owes it a session
            self._end_limit(name, state, row)
            return
        if row.get("parked"):  # worked again: a resume of it held from here is given up if the task is parked anew
            usage_limits.amend(state, name, row["at"], parked=None)
        wait = f"{name} waits, idle, until a Claude account has room (the stopped one resets {_clock_label(row['until'])}) or the harness is switched."

        def say() -> None:
            with self._lock:
                fresh = self._feed.task(name, lean=True)
            if (
                (held := usage_limits.stop_of(state, name)) is None
                or fresh is None
                or not self._limit_moves(fresh, held)
            ):
                return  # a retry of a stop since settled or set aside has nothing to say
            if self._say_kept(name, _LIMIT):
                return  # a paused task waits for its own account, which no other account or harness changes
            with self._lock:  # a second stop while it waits says nothing new
                said = self._memory.has(name, "limit_said")
                self._memory.keep(name, limit_said=True)
            paused = None if said or self._capacity is None else self._capacity.paused(name, _LIMIT)
            text = f"{name} waits, idle: {paused}, or until the harness is switched." if paused else wait
            if not said and self._apply(name, {}, text, again=say).transient:
                with self._lock:  # not written: its retry says it
                    self._memory.keep(name, limit_said=None)

        def unsent(refusal: str) -> None:
            if not start_requests.transient(refusal):  # no retry is owed and no park says it
                self._tell_unreplaced(name, refusal)
            elif re.search(start_requests.NO_ACCOUNT, refusal):
                say()

        if not (admitted := self._room(name, _LIMIT, slot=False, keep=True, at_once=True)):
            if admitted is not None:  # a store that did not answer is no want of an account
                say()
            return
        again = partial(self._send_limit, name)
        due = "usage_limit" if ruled else None  # a wake owed with no rule has spoken already
        resumed = self._resume(name, again, cause="usage_limit", due=due, unsent=unsent)
        if resumed is not None:  # None: refused or unanswered, tried again once the start bound passes
            self._end_limit(name, state, row, resumed)

    def _tell_unreplaced(self: TaskActor, name: str, why: str) -> None:
        """Say that no session could replace the one a usage limit stopped, on a task nothing parks for it."""
        text = f"{name}'s session stopped on a usage limit and no session could replace it: {why}"
        self._apply(name, {}, text, again=partial(self._tell_unreplaced, name, why))

    def _say_kept(self: TaskActor, name: str, verb: str) -> bool:
        """Whether `name`'s `verb` start waits because the board pauses a task out of usage, commented once for each account
        and reset it waits for."""
        if not (paused := self._judge_paused(name, verb)):
            return False
        waits = paused.waits
        with self._lock:
            if self._memory.of(name).get("kept_said") == waits:
                return True
            self._memory.keep(name, kept_said=waits)
        if self._apply(name, {}, f"{name} waits, idle: {waits}.", again=partial(self._tell_kept, name, verb)).transient:
            with self._lock:  # not written: its retry says it
                self._memory.keep(name, kept_said=None)
        return True

    def _judge_paused(self: TaskActor, name: str, verb: str) -> Kept | None:
        # `paused` is only drawn on the card: nothing the actor does reads it as a wait
        paused = self._kept_waiting(name, verb)
        stopped = self._state is not None and name in usage_limits.stopped(self._state)
        # a call queued before its start was withdrawn still says why, and marks no card
        if not (paused and (stopped or self._memory.has(name, "release_due") or self._pending(name))):
            self._end_paused(name)
            return paused
        with self._lock:
            self._memory.keep(name, paused={"event": paused.chip}, paused_verb=verb)
            self._paused_tasks.add(name)
        # no event says an account reset; never sooner than a retry, should the account still read as out at its reset
        self._deadlines.arm(_PAUSED + name, max(paused.resets, self._wall() + self._deadlines.retry))
        return paused

    def _judge_paused_again(self: TaskActor, name: str) -> None:
        with self._lock:
            verb = self._memory.of(name).get("paused_verb")
        if verb is None:
            self._paused_tasks.discard(name)
        else:
            self._judge_paused(name, verb)

    def _end_paused(self: TaskActor, name: str) -> None:
        with self._lock:
            self._paused_tasks.discard(name)
            self._memory.keep(name, paused=None, paused_verb=None)
        self._deadlines.cancel(_PAUSED + name)

    def _tell_kept(self: TaskActor, name: str, verb: str) -> None:
        self._say_kept(name, verb)

    def _warn_out(
        self: TaskActor,
        name: str,
        verb: str,
        row: Mapping[str, Any] | None = None,
        at: float | None = None,
        seen: Unopened | None = None,
    ) -> None:
        """Comment once on `name` that its `verb` start, waiting as `row`, stays on a harness out of usage. The comment
        only informs, so nothing that goes wrong here stops the start: one the store could not judge is judged again from
        what the start was before it ran, `seen`, as of `at`, when it was first judged."""
        if not verb:
            return
        at = self._wall() if at is None else at
        try:
            seen = seen or self._unopened(name, verb, row, at)
            warning = None if seen is None else self._out_warning(name, seen)
            if warning is None or self._out_told(name, warning):
                return
            with self._lock:  # kept until written, so a stop before then leaves it for the next start
                self._memory.keep(name, out_owed=list(warning))
            self.queued(name, partial(self._say_out, name, warning))
        except Exception as error:
            if not isinstance(error, Unavailable) and not locked(str(error)):
                logger.exception("task actor: %s's %s start could not be judged for usage", name, verb)
                return
            logger.warning("task actor: %s's %s start is judged for usage again: %s", name, verb, error)

            def again() -> None:
                self._warn_out(name, verb, row, at, seen)

            self._owe(name, f"{again.__qualname__}:{verb}", again)

    def _unopened(self: TaskActor, name: str, verb: str, row: Mapping[str, Any] | None, at: float) -> Unopened | None:
        """What `name`'s `verb` start is before it runs; None for an asked one already over, whose named harness is no
        longer known."""
        if row is None and verb == _ASK and self._state is not None:
            row = start_requests.waiting_of(self._state, name)
            if row is None:
                return None
        with self._lock:
            now = self._feed.task(name, lean=True)
        named = bool((row or {}).get("start", {}).get("harness"))
        return Unopened(verb, named, bool(now) and now["state"] == self._feed.roles.ready, at)

    def _out_told(self: TaskActor, name: str, warning: OutWarning) -> bool:
        """Whether `name` was already told of this outage of the warned harness, which lasts until the reset it was told,
        whatever else the warning would now say."""
        with self._lock:
            said = self._memory.of(name).get("out_said")
        return bool(said) and said[0] == warning.harness and (not said[1] or self._wall() < said[1])

    def _say_out(self: TaskActor, name: str, warning: OutWarning) -> None:
        def again() -> None:
            self._say_out(name, warning)

        if self._out_told(name, warning):  # queued again before the first was written
            with self._lock:
                self._memory.keep(name, out_owed=None)
            return
        if self._apply(name, {}, warning.text, again=again).ok:
            with self._lock:
                self._memory.keep(name, out_said=[warning.harness, warning.until], out_owed=None)

    def _say_refused(self: TaskActor, name: str, refusal: str, verb: str) -> None:
        """Say that `name` is paused when `refusal`, which its `verb` start was just given, is for want of an account."""
        if re.search(start_requests.NO_ACCOUNT, refusal):  # queued: a store that raises here must not drop the retry
            self.queued(name, partial(self._tell_kept, name, verb))

    def _limit_moves(self: TaskActor, agent: dict[str, Any], row: Mapping[str, Any]) -> bool:
        """Whether `row`, the usage-limit stop of `agent`'s holder, is answered now: it cut work off (In Progress, in
        Review, or in Needs attention on an answer that keeps the task there), or a wake is owed to the stopped session.
        A frozen task's is not, nor one whose replacement failed until it is woken again."""
        roles = self._feed.roles
        if agent.get("frozen") or row.get("failed"):
            return False
        return (
            bool(row.get("wake"))
            or agent["state"] in (roles.working, roles.review)
            or (agent["state"] == roles.attention and derivation.held_answer(agent) is not None)
        )

    def _end_limit(
        self: TaskActor, name: str, state: Bucket, row: dict[str, Any], resumed: bool | None = None, keep: bool = False
    ) -> None:
        """Stop answering `name`'s usage-limit stop, `resumed` being what its one resume answered, None when none is
        made. It is settled unless `keep` or the resume failed: a kept one still tells that its session takes no turn."""
        self._stop_waiting(name, _LIMIT, started=bool(resumed), held=resumed is None)
        with self._lock:
            if not self._asked_for(name):  # another start asked since keeps its runs and its card
                self._end_paused(name)
                # given up while the stop still tells its session apart; a retry the resume owes finds no stop to answer
                if resumed is None:
                    self._end_unmade(name)
            self._memory.keep(name, limit_said=None)
        if resumed is False:  # nothing replaced the session: only a wake or a start tries again
            usage_limits.amend(state, name, row["at"], failed=True)
        elif keep:
            usage_limits.amend(state, name, row["at"], parked=True)
        else:
            usage_limits.settle(state, name, row["at"])

    def _send_pick(self: TaskActor, name: str) -> None:
        """Start the session the scheduler picked `name` for once Sessions has room: the row it left waiting carries the
        prompt. The actor's own read of the task may not show it yet, so the start waits on room alone: the session
        service refuses a task that is not startable."""
        if (session_start := self._session_start) is None or self._state is None:
            return
        row = start_requests.waiting(self._state).get(name)
        if row is None or row["verb"] != _PICK:
            return
        if self._alive(name):
            self._stop_waiting(name)  # a live session holds it: nothing to start
            return
        with self._lock:
            agent = self._feed.task(name, lean=True)
        owner = agent if agent is not None and self._owns_alert(agent) else None
        if owner is None:
            if not self._room(name, _PICK, keep=True):
                return
        elif not self._owner_due(name, owner):
            return

        def dispatch() -> Any:
            with self._caused(name, "autopilot"):  # the reason of a first session nothing else gives one
                return session_start(name, "Start", "")

        if self._attempt(name, dispatch, lambda: self._send_pick(name)):
            if owner is not None:
                with self._lock:
                    self._memory.keep(name, owner_started=derivation.entered(owner))
            self._stop_waiting(name)

    def _send_ask(self: TaskActor, name: str) -> None:
        """Launch the session `POST /api/v1/tasks/{id}:start` handed over, with the harness, mode, model, effort and verb it
        named; the request already judged the task startable. Where the policy's rules decide starts it waits while no
        account of its harness has room, never for the session cap or headroom."""
        if (ask_start := self._ask_start) is None or self._state is None:
            return
        row = start_requests.waiting_of(self._state, name)
        if row is None or row["verb"] != _ASK:
            return
        if self._policy is not None and self._policy.decides_starts:
            with self._lock:
                now = self._feed.task(name, lean=True)
            if not self._room_in(name, _ASK, now["state"] if now else None):
                return
        if self._attempt(name, lambda: ask_start(name, **row["start"]), lambda: self._send_ask(name)):
            self._stop_waiting(name, _ASK)

    def _attempt(
        self: TaskActor,
        name: str,
        start: Callable[[], object],
        again: Callable[[], None],
        held: Callable[[str], bool] = start_requests.transient,
    ) -> bool:
        """Run `start`; whether it is over, which ends the runs waiting on it. A refusal `held` takes leaves them waiting
        and runs `again` once the start bound passes; any other failure fails them and is kept for `touch_failed_starts`
        to park. A `moot` refusal fails none of them, and one for a finished task is not kept."""
        if self._feed.is_archived(name):  # an archive can land while an earlier try of this start is in flight
            self._end_unmade(name)
            self._give_back(name)
            return True
        row = None if self._state is None else start_requests.waiting_of(self._state, name)
        self._warn_out(name, (row or {}).get("verb", ""), row)  # judged before it opens a session
        recorded = {name} if row and row.get("silence_recorded") else set()
        token = SILENCE_RECORDED.set(recorded)
        try:
            start()
        except Exception as error:
            if self._state is not None and name in recorded:
                start_requests.mark_silence_recorded(self._state, name)
            if self._state is not None and getattr(error, "unanswered", False):
                start_requests.mark_unanswered(self._state, name)
            if held(str(error)):
                logger.warning("task actor: %s's session start is tried again: %s", name, error)
                self._retry_later(name, again)
                self._say_refused(name, str(error), (row or {}).get("verb", ""))
                return False
            if start_requests.refused_finished(str(error)):  # no failed start: a reopened task is not parked on it
                logger.info("task actor: %s's session is not started: %s", name, error)
            else:
                logger.warning("task actor: no session could be started for %s: %s", name, error)
                if self._state is not None:  # `touch_failed_starts` parks it with the reason
                    # the harness it ran on, else the one an asked start named, as a refused switch did
                    named = getattr(error, "on_harness", "") or (row or {}).get("start", {}).get("harness") or ""
                    start_requests.fail(self._state, name, str(error), getattr(error, "board_fault", False), named)
            # a running session holds the task, or it finished: nothing failed
            self._policy_ran(name, None if start_requests.moot(str(error)) else str(error))
            self._give_back(name)
        else:
            self._policy_ran(name, None)
            self._sent(name)
        finally:
            SILENCE_RECORDED.reset(token)
        return True

    def _end_unmade(
        self: TaskActor, name: str, started: bool = False, note: str | None = None, *, gone: bool = False
    ) -> None:
        """End the runs waiting on a start of `name` that no try is left to make: done with `note` when `started`, its
        session heard starting or its start call made, or when a running session holds the task, else failed, the one
        failure of a start given up. A session stopped on its usage limit runs on, and is no start. A restart under way
        stands in for the start of a task not `gone`: its session start, or its failure, ends them. A start waiting to
        replace the session coming back is still to be made, whatever starts."""
        if self._policy is None or not self._policy.waiting_starts(name):  # asked first: `_alive` asks the adapter
            return
        if not gone and (self._replacing(name) or (not started and self._under_restart(name))):
            return
        # a session record not yet ended is no evidence: one that crashed, or was stopped on its limit, stays that way
        made = started or (self._alive(name) and (self._state is None or name not in usage_limits.stopped(self._state)))
        self._policy_ran(name, None if made else _GIVEN_UP, note)

    def _pending(self: TaskActor, name: str) -> bool:
        """Whether something is still to start `name`: an owed retry or send, or a start asked for (`_asked_for`)."""
        with self._lock:
            if name in self._retries.owed or f"{_OWED}{name}:send" in self._retries.later:
                return True
        return self._asked_for(name)

    def _asked_for(self: TaskActor, name: str) -> bool:
        """Whether a policy's start of `name` or a waiting one is still to be sent."""
        with self._lock:
            if self._memory.has(name, "policy_start"):
                return True
        return self._state is not None and start_requests.waiting_of(self._state, name) is not None

    def _end_dropped(self: TaskActor, name: str) -> None:
        """Behind what is queued for `name` now, give up the runs waiting on a start of it that nothing is left to
        make."""

        def end() -> None:
            with self._lock:
                if not self._pending(name):
                    self._end_unmade(name)

        if self._policy is not None and self._policy.waiting_starts(name):
            self._queue(name, end)

    def _switch_answered(self: TaskActor, name: str) -> None:
        """A switch of `name` is answered: a start it was refused is not sent again, so what that left waiting is given
        up, though the task's holder runs on."""
        with self._lock:
            if not self._pending(name):
                self._policy_ran(name, _GIVEN_UP)

    def _policy_ran(self: TaskActor, name: str, failed: str | None, note: str | None = None) -> None:
        if self._policy is not None:
            self._policy.end_starts(name, failed, note)

    def _policy_done(self: TaskActor, name: str) -> None:
        with self._lock:
            self._memory.keep(name, policy_start=None)
        self._stop_waiting(name)

    def _retry_later(self: TaskActor, name: str, again: Callable[[], None]) -> None:
        """Run `again` once the start bound has passed, unless a session starts first. A run of a start that `again`
        leaves with nothing to make it is given up."""

        def retried() -> None:
            again()
            self._end_dropped(name)

        with self._lock:
            self._retries.owed[name] = retried
        self._deadlines.arm(_RETRY + name, self._wall() + self._limits.attach_s)
