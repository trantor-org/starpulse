"""Restarting or resuming a lost or unstarted session, and the restart a request asked for."""

import math
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.shared import _RESTARTED, _STARTED, logger
from starpulse.actor.adapters.outbound.task_memory import digest
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.actor.model.move_rules import watches_field
from starpulse.actor.model.session_memory import STARTED
from starpulse.board.model.acceptance import resolved
from starpulse.board.model.writes import Raced, locked
from starpulse.event_log.asks import start_requests
from starpulse.harness.model.harness import HARNESS
from starpulse.pulls.ports.stored_pulls import stored_pull
from starpulse.sessions.checkpoint import checkpoint_comment, resume_prompt
from starpulse.sessions.ports.session import SessionRefused

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
    from starpulse.actor.application.commands.policy_actions import Due
    from starpulse.event_log.state.bucket import Bucket
    from starpulse.sessions.ports.harness import RunningSession, SessionRestarts

#: The `resumed` flag of a resume sent in Review: it spends Review's try alone, so a send-back is resumed even after a
#: refused one.
_OPERATOR_RESUME = "operator"


class RestartMixin:
    def restarts_asked(self: TaskActor) -> None:
        """The follower's callback for the restarts requests asked for: each is done in its task's own turn."""
        if self._state is None:
            return
        for holder, name in start_requests.restarts(self._state).items():
            self.queued(name, partial(self._restart_asked, name, holder))

    def _restart_asked(self: TaskActor, name: str, holder: str) -> None:
        """Do the restart of `holder` asked on `name`, then take the ask back. A failure no retry mends is said on the
        task, so the ask never stays behind to refuse the next one."""
        state, sessions = self._state, self._session_restarts
        if state is None or sessions is None or start_requests.restart_asked(state, holder) != name:
            return  # ended since this call was queued
        try:
            done = self._hand_over(name, holder, sessions, state)
        except Exception as error:
            if isinstance(error, Raced) or locked(str(error)):
                raise  # `queued` runs it again
            logger.exception("task actor: the restart of %s failed", name)
            self._not_restarted(name, holder, str(error))
            done = True
        if done:
            start_requests.restarted(state, holder)

    def _busy(self: TaskActor, name: str, running: RunningSession) -> str:
        """Why `running` cannot be cut off now, empty when it can: its hooks last told of a turn's start, or of a settle
        that waits on a job of its own. No hook tells of an interrupt, so a turn its user interrupted counts as running."""
        woke, heard = self._woke(name), self._session_of(name)
        if (
            not woke
            and heard is not None
            and heard.event == derivation.SESSION_SETTLED
            and heard.session in ("", running.session)
        ):
            return "a background job it waits on is running" if heard.waiting else ""
        return "a turn or tool call is running" if woke else ""

    def _busy_since_stopped(self: TaskActor, name: str, running: RunningSession) -> str:
        """`_busy` of a session its user stopped, whose answer is owed: the stop ended the turn no hook told the end of,
        unless a program's prompt has started another since."""
        busy = self._busy(name, running)
        if not busy or not self._woke(name) or self._session_restarts is None:
            return busy
        interrupted = self._session_restarts.interrupted_at(running)
        if not interrupted or interrupted <= self._prompted_at(name):
            return busy
        return "a background job is running" if self._background_at(name) is not None else ""

    def _prompted_at(self: TaskActor, name: str) -> float:
        """When a hook last told that a turn of `name`'s holder started; past any time when none is kept."""
        trail = (self._feed.machine_task(HARNESS.name, name) or {}).get("trail") or ()
        starts = [step["at"] for step in trail if step["event"] == STARTED]
        # the read model may not have folded the one this actor heard
        return max([*starts, *filter(None, [self._memory.of(name).get("prompted_at")])], default=math.inf)

    def _restartable(self: TaskActor, name: str, holder: str, sessions: SessionRestarts) -> RunningSession | str:
        """The session to restart, else why it is not one."""
        running = sessions.running(holder, self._feed.continuation(name))
        if running is None:
            return f"session {holder} is not running"
        # one of no known folder would reopen in the wrong one
        return running if running.cwd else f"session {holder} has no known folder to resume it in"

    def _hand_over(self: TaskActor, name: str, holder: str, sessions: SessionRestarts, state: Bucket) -> bool:
        """Checkpoint the task on a comment, stop its holder's session and resume it. A session that ended since the
        request, or does not stop, is said on the task and left alone; one that does not resume parks the task, and one
        of a task that finished is left stopped. False
        keeps the restart asked: the session is busy, until it settles, or a locked database holds the checkpoint back."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
        assignee = "" if agent is None else agent.get("assignee") or ""
        if agent is None or assignee not in (holder, ""):
            return True
        running = self._restartable(name, holder, sessions)
        if isinstance(running, str):
            if not self._under_restart(name):  # one cut short after its stop is resumed by its start bound
                self._not_restarted(name, holder, running)
            return True
        if not assignee:  # an end releases the task before this runs, but this session runs on
            return True
        if self._busy(name, running):
            return False
        pulls = [found for url in self._feed.cited(name) if (found := stored_pull(self._store, url))]
        kept = {"actorMemory": self._memory.of(name), "pulls": pulls}  # the memory kept may not be on the record yet
        checkpoint, text = checkpoint_comment(agent["state"], {**(self._read(name) or {}), **kept})
        start_requests.keep_checkpoint(state, name, checkpoint)
        written = self._apply(
            name, {}, text, again=lambda: self.queued(name, partial(self._restart_asked, name, holder)), session=holder
        )
        if not written.ok:
            start_requests.keep_checkpoint(state, name, None)
            logger.warning("task actor: %s is not restarted, its checkpoint was not written: %s", name, written.output)
            return not written.transient
        # it may have turned busy or ended while the checkpoint was written
        running = self._restartable(name, holder, sessions)
        if isinstance(running, str):
            self._not_restarted(name, holder, running)  # an end heard from here on is a loss
            self._restart_unstarted(name)  # one already heard as that stop is a lost session now
            return True
        if self._busy(name, running):
            self._withdraw_restart_checkpoint(name)
            return False
        try:
            sessions.stop(running)
        except SessionRefused as refused:
            self._not_restarted(name, holder, f"session {running.session} did not stop: {refused}")
            return True
        if self._feed.finished([name]):  # it can finish while its session is checkpointed and stopped
            why = start_requests.finished_refusal(name)
            self._policy_ran(name, None, why)  # a policy's start the restart stood in for has none left to make
            self._not_restarted(name, holder, why)
            self._restart_unstarted(name)  # an end already heard as that stop releases the task
            return True
        resumed = sessions.resume(running, resume_prompt(name, checkpoint))
        if resumed is None:
            self._await_report(name, running.session)
        elif not resumed:
            self._not_resumed(name, holder, running.session)
        return True

    def _await_report(self: TaskActor, name: str, session: str) -> None:
        """The resume of `session` was still under way at its command's limit: the restart's start bound, not this limit,
        parks the task unless the session reports in first."""
        with self._lock:
            if self._restart_checkpoint(name) is not None:  # its stop is not heard yet: the restart begins here
                self._restart_began(name, session)
            if self._memory.has(name, "restarting"):
                self._memory.keep(name, resume_unanswered=True)

    def _not_restarted(self: TaskActor, name: str, holder: str, why: str) -> None:
        self._withdraw_restart_checkpoint(name)  # no stop of this restart is left to hear
        self._apply(name, {}, f"Not restarted: {why}", session=holder)
        self._end_dropped(name)
        self._resend_policy(name)  # a policy's start that waited on this restart

    def _not_resumed(self: TaskActor, name: str, holder: str, session: str) -> None:
        """Park the task whose stopped `session` did not resume; a lane that parks no failed start says it on the task."""
        why = f"session {session} was stopped for a restart and did not resume"
        if self._replaces_unresumed(name):
            return
        self._policy_ran(name, why)
        with self._lock:
            # the restart is over: its start bound resumes nothing past the park, and no stop of it is left to hear
            self._memory.keep(name, restarting=None, resumed=True)
            self._withdraw_restart_checkpoint(name)
            agent = self._feed.task(name, lean=True)
            if agent is not None and watches_field(self._waits.get(agent["state"], {}), "failed_start"):
                self._fail_start(name, why, "could not be restarted", fault=derivation.RESTART_FAULT)
                return
        self._not_restarted(name, holder, why)

    def _replaces_unresumed(self: TaskActor, name: str) -> bool:
        """Whether a policy asked for a new session of `name`, which needs nothing of one that did not resume: its resume
        is then over, and the new one is sent."""
        with self._lock:
            if not self._replacing(name):
                return False
            self._memory.keep(name, restarting=None, resumed=None)
            self._withdraw_restart_checkpoint(name)
        self._deadlines.cancel(_STARTED + name)
        self._resend_policy(name)
        return True

    def _lose(self: TaskActor, name: str, **flags: Any) -> None:
        """`name` lost its holder with no end heard, as the `flags` say (a release owed its start, a resume the room held, a
        nudge no session could take): the loss is marked on its record, which a
        restart keeps, and the task touched; its `lost_session` row answers it, as the rules for a lost one say."""
        with self._lock:
            self._memory.keep(name, lost=True, **flags)
            self.touch([TaskTouched(name, Trigger.ON_IDLE, "holder lost")])
        self._end_dropped(name)  # behind the resume that touch queued, if it found one to make

    def _say_stays_closed(self: TaskActor, name: str) -> None:
        why = "reopened session ended again with no turn run in it, so it stays closed until the question is answered."
        self._apply(name, {}, f"{name}'s {why}", again=lambda: self._say_stays_closed(name))

    def _resume_lost(self: TaskActor, name: str, lost: derivation.Lost) -> None:
        """Resume the holder of `name` once, by the actor's `resume` verdict, one start, which moves the claim to the
        session; the task keeps its lane. One held for room, or whose start was not answered, is asked again by its own
        timer."""
        with self._lock:
            if (answered := self._session_of(name)) is not None:
                self._memory.keep(name, lost_answered=answered.seq)
            if lost.stays_closed:
                self._memory.keep(name, resume_held=None, unreachable=None, lost=None)
                self._say_stays_closed(name)
                return
            if (holder := self._holder(name)) and not self._replaceable(holder):
                self._memory.keep(name, resume_held=None, unreachable=None, lost=None, awaited=None)
                logger.warning("task actor: %s is not resumed: %s cannot be watched", name, holder)
                return
            if lost.boot:  # the host's boot is no fault of the task's: its one resume is whole again
                self._memory.keep(name, resumed=None, resumes=None, rebooted=self._wall())
            memory = self._memory.of(name)
            unreachable = bool(memory.get("unreachable"))
            self._memory.keep(name, resume_held=None, unreachable=None, lost=None, awaited=None)
            if not lost.operators and isinstance(memory.get("resumed"), str):
                self._memory.keep(
                    name, resumed=None
                )  # a lane's mark, "operator" or an older "review"; the working lane's is True
            if lost.owed:  # its start is owed whatever resumed predates it; this resume is that start, sent once
                self._memory.keep(name, release_due=None, resumed=None)

            def again() -> None:
                self._lose(name, unreachable=True if unreachable else None, reopened=None)

            verb = "revive" if self._memory.has(name, "revive") else "resume"
        cause_due = None if lost.owed else "answer" if verb == "revive" else "lost"
        # a Review task takes no slot, and waits for headroom
        if not self._room(name, verb, slot=not lost.operators, at_once=not lost.operators):
            logger.info("task actor: %s has no live session and its resume waits for room", name)
            with (
                self._lock
            ):  # held: a reconciler reading the task row leaves it to the actor rather than starting past it
                self._memory.keep(
                    name,
                    resume_held=True,
                    unreachable=True if unreachable else None,
                    **({"release_due": True} if lost.owed else {}),  # still owed: the send at room asks again
                )
            return
        with self._lock:
            flag = _OPERATOR_RESUME if lost.operators else True
            self._memory.keep(name, resumed=flag)  # before the start, so a start heard during the hook's wait clears it
            if lost.parked:
                self._memory.keep(name, reopened=True)  # until a turn runs in it, or the task leaves the lane
        cause = "host_boot" if lost.boot else "operator_answer" if verb == "revive" else "holder_lost"
        # a start owed to a release is the `wake` rule's, which already spoke
        reason = self._answer_notice(name) if cause_due == "answer" else ""
        if not (resumed := self._resume(name, again, cause=cause, due=cause_due, reason=reason)):
            with self._lock:  # refused, nothing was reopened; unanswered (None), the start may still come
                self._memory.keep(name, reopened="unanswered" if resumed is None and lost.parked else None)
            return
        with self._lock:
            if not lost.parked:
                self._memory.count(name, lost.key, lost.count + 1)
            self._memory.keep(name, revive=None)
            if not (lost.operators or lost.boot):  # a host boot is no fault of the task's
                self._count_phase_resume(name)

    def _count_phase_resume(self: TaskActor, name: str) -> None:
        """Count a working holder's resume against the phase it is in: a phase-final event since starts the count anew."""
        if (agent := self._feed.task(name, lean=True)) is None:
            return
        _, resumes = self._port.phase_resumes(agent)
        self._memory.keep(name, phase_resumes=[self._phase_entry(agent)[1], resumes + 1])

    def _restart_checkpoint(self: TaskActor, name: str) -> str | None:
        """The restart checkpoint when the end heard is the stop of that restart: the one its route kept, withdrawn once
        heard. The route resumes the same session itself, so the end is no loss of the holder."""
        return None if self._state is None else start_requests.checkpoint_of(self._state, name)

    def _withdraw_restart_checkpoint(self: TaskActor, name: str) -> None:
        if self._state is not None:
            start_requests.keep_checkpoint(self._state, name, None)

    def _under_restart(self: TaskActor, name: str) -> bool:
        """Whether a client is stopping and resuming the task's holder: its checkpoint is kept and no stop heard yet,
        or its stop is heard and no session started. The actor then starts no session of its own."""
        return self._memory.has(name, "restarting") or self._restart_checkpoint(name) is not None

    def _has_due(self: TaskActor, name: str, cause: str, *, restarts: bool = False) -> bool:
        return self._due_rules is not None and self._due_rules.has_due(name, cause, restarts=restarts)

    def _raise_due(self: TaskActor, name: str, cause: str, reason: str = "") -> Due | None:
        """Raise `session_due` for `name`: what the caller carries out for it, None where no rule says to."""
        if self._due_rules is None:
            return None
        return self._due_rules.due(name, cause, self.policy_start, self.policy_move, self.policy_keeps, reason)

    def _resume(
        self: TaskActor,
        name: str,
        again: Callable[[], None],
        before: str = "",
        *,
        cause: str,
        due: str | None = None,
        unsent: Callable[[str], None] | None = None,
        reason: str = "",
    ) -> bool | None:
        """Run the actor's `resume`, one start, and arm the bound on its start. With `due` it is a restart of the actor's
        own: the rules for that cause say its words, and with none nothing is started; False then. A resume the board or the terminal did
        not answer (`transient`) parks nothing: `again` runs once the start
        bound has passed, unless a session started meanwhile; None then, `unsent` having heard why, as it does of a
        failure on a task out of In Progress, which parks nothing. A `moot` refusal, as when another session holds the
        task, parks nothing; False then. Any other failure parks a task still In Progress (`_fail_start`) naming why
        after `before`; False then. The session it starts names `cause` as why."""
        raised = None
        if due is None and cause == "operator_answer":  # an answer is read alone, with no rule's words
            with self._lock:
                self._memory.keep(name, words=None)
        if due is not None:
            raised = self._raise_due(name, due, reason)
            if raised is None:
                logger.info("task actor: %s is not restarted: no rule wakes a session for %s", name, due)
                with self._lock:
                    self._memory.keep(name, resumed=None)
                return False
            with self._lock:
                self._memory.keep(name, words=raised.words or None)
        # armed before the call, which can outlast a settle: a start on its way is not one that never came
        self._deadlines.arm(_STARTED + name, self._wall() + self._limits.attach_s)
        try:
            with self._caused(name, cause), self._under_answer(name, raised if due == "answer" else None):
                self._idle(name, "resume")
        except Exception as error:
            if raised is not None:
                if start_requests.moot(str(error)) or start_requests.transient(str(error)):
                    raised.dropped()
                else:
                    raised.ended(str(error))
            if self._replaces_unresumed(name):
                logger.info("task actor: %s is not resumed (%s), and a new session replaces it: %s", name, cause, error)
                return False
            if start_requests.moot(str(error)):
                self._deadlines.cancel(_STARTED + name)  # refused, not lost: no start is on its way
                logger.info("task actor: %s is not resumed (%s): %s", name, cause, error)
                self._policy_ran(name, None)  # nothing failed
                with self._lock:
                    self._memory.keep(name, resumed=None)  # no resume of this actor's: the holder's end is a new loss
                return False
            if start_requests.transient(str(error)):
                logger.warning(
                    "task actor: %s has no live session and its resume (%s) is tried again: %s", name, cause, error
                )
                self._deadlines.cancel(_STARTED + name)  # `again` arms its own
                with self._lock:
                    self._memory.keep(name, resumed=None)
                self._retry_later(name, again)
                self._say_refused(name, str(error), "resume")
                if unsent is not None:
                    unsent(str(error))
                return None
            logger.warning("task actor: %s has no live session and could not be resumed: %s", name, error)
            self._policy_ran(name, str(error))  # given up: a run an earlier held try left waiting fails
            with self._lock:
                now = self._feed.task(name, lean=True)
                if now and now["state"] == self._feed.roles.working:  # a parked task is already with the operator
                    # no session started, so a later return to In Progress resumes it
                    self._memory.keep(name, resumed=None)
                    why = f"{before}no session can start for it: {error}"
                    if not self._carries_on(name, why):
                        self._fail_start(
                            name,
                            why,
                            "could not be resumed",
                            board_fault=getattr(error, "board_fault", False),
                            fault=derivation.RESUME_FAULT,
                        )
                elif unsent is not None:
                    unsent(str(error))
            return False
        if raised is not None:
            raised.ended(None)
        return True

    def _restarted(self: TaskActor, name: str, agent: dict[str, Any], before: str) -> bool:
        """Whether the board's one restart of a dispatch that never started is spent at `agent`'s progress and criteria, so
        the caller moves the task to Needs attention. Otherwise, or while a restart still waits for room, the restart is
        kept for the caller to send once it releases the lock (`_send_restart`): a `resume` once Sessions has room,
        whose park on a failure names why after `before`."""
        memory = self._memory.of(name)
        key = digest((self._progress(agent), tuple(resolved(item) for item in agent.get("criteria", ()))))
        if memory.get("restart") is None and memory.get("restarted") == key:
            self._memory.keep(name, restarted=None)
            return True
        self._memory.keep(name, restarted=key, restart=memory.get("restart") or before)
        return False

    def _send_restart(self: TaskActor, name: str) -> None:
        with self._lock:
            before = self._memory.of(name).get("restart")
            now = self._feed.task(name, lean=True)
        if before is None or now is None or now["state"] != self._feed.roles.working or now.get("frozen"):
            self._stop_waiting(name)  # sent already, or the task left In Progress or was frozen while it waited
            with self._lock:
                self._memory.keep(name, restart=None)
            return
        if not self._room(name, "restart", at_once=True):
            logger.info("task actor: %s's restart waits for room", name)
            return
        with self._lock:
            self._memory.keep(name, restart=None)
        again = partial(self._restart_again, name, before)
        if self._resume(name, again, before, cause="restart", due="start_unheard") is False:
            # parked: a return to In Progress starts its nudges and restart afresh
            with self._lock:
                self._memory.keep(name, resumes=None, restarted=None)

    def _restart_again(self: TaskActor, name: str, before: str) -> None:
        with self._lock:
            self._memory.keep(name, restart=before)
        self._send_restart(name)

    def _restart_began(self: TaskActor, name: str, session: str) -> None:
        """Keep the restart of `session`: it has its one resume anew, and one not started within the start bound is
        lost."""
        self._memory.keep(name, resumes=None, resumed=True, restarting=session, resume_unanswered=None)
        self._deadlines.arm(_RESTARTED + name, self._wall() + self._limits.attach_s)
        self._withdraw_restart_checkpoint(name)

    def _restart_unstarted(self: TaskActor, name: str) -> None:
        """The start bound on a restart fell with no `SESSION_STARTED` heard: its session, unless seen live, is lost, and
        one whose resume never answered did not resume."""
        with self._lock:
            memory = self._memory.of(name)
            session, unanswered = memory.get("restarting"), memory.get("resume_unanswered")
            if not session:
                return
            self._memory.keep(name, restarting=None, resumed=None, resume_unanswered=None)
            if self._session_live(name):
                return
            if unanswered:
                self._not_resumed(name, self._holder(name), str(session))
                return
            # resumed with no open work too: no nudge is left to do it
            self._memory.keep(name, lost=True, unreachable=True)
            # under the lock: a session starting between would lose its lease
            self.harness_event(name, derivation.SESSION_ENDED, session=str(session))
