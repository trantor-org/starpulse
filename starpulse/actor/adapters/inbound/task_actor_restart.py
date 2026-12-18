"""Restarting or resuming a lost or unstarted session."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound import task_actor_shared as shared
from starpulse.actor.adapters.inbound.task_actor_shared import _RESTARTED, _STARTED, logger
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.board.model.acceptance import resolved
from starpulse.event_log import start_requests
from starpulse.pulls.adapters.inbound.task_memory import digest

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
lazy from starpulse.contracts import operator_ask

#: The `resumed` flag of a resume sent in Review: it spends Review's try alone, so a send-back is resumed even after a
#: refused one.
_OPERATOR_RESUME = "operator"


class RestartMixin:
    def _lose(self: TaskActor, name: str, **flags: Any) -> None:
        """`name` lost its holder with no end heard, as the `flags` say (a release owed its start, a resume the room held, a
        nudge no session could take, a move into Needs attention with no holder): the loss is marked on its record, which a
        restart keeps, and the task touched; its `session_lost` row answers it."""
        with self._lock:
            self._memory.keep(name, lost=True, **flags)
            self.touch([TaskTouched(name, Trigger.ON_IDLE, "holder lost")])

    def _resume_lost(self: TaskActor, name: str, lost: derivation.Lost) -> None:
        """Resume the holder of `name` once, by the actor's `resume` verdict, the session-start service's one start (a
        transcript to reopen is resumed, none starts fresh), which moves the claim to the session; the task keeps its lane.
        One held for room, or whose start the service did not answer, is asked again by its own timer."""
        with self._lock:
            if (answered := self._session_of(name)) is not None:
                self._memory.keep(name, lost_answered=answered.seq)
            if lost.boot:  # the host's boot is no fault of the task's: its one resume is whole again
                self._memory.keep(name, resumed=None, resumes=None, resume_sent=None, rebooted=self._wall())
            memory = self._memory.of(name)
            unreachable = bool(memory.get("unreachable"))
            entered = bool(memory.get("entered"))
            self._memory.keep(name, resume_held=None, unreachable=None, entered=None, lost=None, awaited=None)
            if not lost.operators and isinstance(memory.get("resumed"), str):
                self._memory.keep(
                    name, resumed=None
                )  # a lane's mark, "operator" or an older "review"; the working lane's is True
            if lost.owed:  # its start is owed whatever resumed predates it; this resume is that start, sent once
                self._memory.keep(name, release_due=None, resumed=None)

            def again() -> None:
                self._lose(name, unreachable=True if unreachable else None, entered=True if entered else None)

            if (
                lost.parked
                and not lost.reentered
                and self._wall() < float(memory.get("resume_sent") or 0) + shared._START_BOUND_S
            ):
                self._retry_later(name, again)
                return  # a resume sent not a start bound ago may yet start; none sends more often than that
            verb = "revive" if self._memory.has(name, "revive") else "resume"
        if not self._room(name, verb, slot=not lost.operators):  # no task in the operator's lanes takes a slot
            logger.info("task actor: %s has no live session and its resume waits for room", name)
            with (
                self._lock
            ):  # held: a reconciler reading the task row leaves it to the actor rather than starting past it
                self._memory.keep(
                    name,
                    resume_held=True,
                    unreachable=True if unreachable else None,
                    entered=True if entered else None,
                    **({"release_due": True} if lost.owed else {}),  # still owed: the send at room asks again
                )
            return
        with self._lock:
            flag = _OPERATOR_RESUME if lost.operators and not lost.parked else True
            self._memory.keep(name, resumed=flag)  # before the start, so a start heard during the hook's wait clears it
            if lost.parked:
                self._memory.keep(name, resume_sent=self._wall())
        cause = "host_boot" if lost.boot else "operator_answer" if verb == "revive" else "holder_lost"
        if self._resume(name, again, cause=cause):
            with self._lock:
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

    def _restart_checkpoint(self: TaskActor, name: str, agent: dict[str, Any]) -> str | None:
        """The restart checkpoint when the end heard is the stop of that restart: the task's latest comment, not yet spent
        on an earlier stop. The client resumes the same session itself, so the end is no loss of the holder."""
        latest = (self._comments(agent) or [""])[-1]
        spent = self._memory.of(name).get("restart_spent")
        return latest if latest.startswith(operator_ask.RESTART_CHECKPOINT) and latest != spent else None

    def _under_restart(self: TaskActor, name: str, agent: dict[str, Any]) -> bool:
        """Whether a client is stopping and resuming the task's holder: its checkpoint is posted and no stop heard yet,
        or its stop is heard and no session started. The actor then starts no session of its own."""
        return self._memory.has(name, "restarting") or self._restart_checkpoint(name, agent) is not None

    def _resume(self: TaskActor, name: str, again: Callable[[], None], before: str = "", *, cause: str) -> bool | None:
        """Run the actor's `resume`, the session-start service's one start, and arm the bound on its start. A resume
        the board or the session-start service did not answer (`transient`) parks nothing: `again` runs once the start
        bound has passed, unless a session started meanwhile; None then. One refused because another session holds the
        task parks nothing; False then. Any other failure parks a task still In Progress (`_fail_start`) naming why
        after `before`; False then. The session it starts names `cause` as why."""
        try:
            with self._caused(name, cause):
                self._idle(name, "resume")
        except Exception as error:
            if start_requests.held_elsewhere(str(error)):
                logger.info("task actor: %s is not resumed, another session runs it: %s", name, error)
                with self._lock:
                    self._memory.keep(name, resumed=None)  # no resume of this actor's: the holder's end is a new loss
                return False
            if start_requests.transient(str(error)):
                logger.warning("task actor: %s has no live session and its resume is tried again: %s", name, error)
                with self._lock:
                    self._memory.keep(name, resumed=None)
                self._retry_later(name, again)
                return None
            logger.warning("task actor: %s has no live session and could not be resumed: %s", name, error)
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
                            "Start one by hand or rescope?",
                            ("start a session on it by hand", "rescope the task"),
                            getattr(error, "board_fault", False),
                            unstarted=True,
                        )
            return False
        self._deadlines.arm(_STARTED + name, self._wall() + shared._START_BOUND_S)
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
        if not self._room(name, "restart"):
            logger.info("task actor: %s's restart waits for room", name)
            return
        with self._lock:
            self._memory.keep(name, restart=None)
        if self._resume(name, lambda: self._restart_again(name, before), before, cause="restart") is False:
            # parked: a return to In Progress starts its nudges and restart afresh
            with self._lock:
                self._memory.keep(name, resumes=None, restarted=None)

    def _restart_again(self: TaskActor, name: str, before: str) -> None:
        with self._lock:
            self._memory.keep(name, restart=before)
        self._send_restart(name)

    def _restart_began(self: TaskActor, name: str, session: str, checkpoint: str) -> None:
        """Keep the restart of `session`: it has its one resume anew, and one not started within the start bound is
        lost."""
        self._memory.keep(name, resumes=None, resumed=True, restarting=session, restart_spent=checkpoint)
        self._deadlines.arm(_RESTARTED + name, self._wall() + shared._START_BOUND_S)

    def _restart_unstarted(self: TaskActor, name: str) -> None:
        """The start bound on a restart fell with no `SESSION_STARTED` heard: its session, unless seen live, is lost."""
        with self._lock:
            session = self._memory.of(name).get("restarting")
            if not session:
                return
            self._memory.keep(name, restarting=None, resumed=None)
            if self._session_live(name):
                return
            # resumed with no open work too: no nudge is left to do it
            self._memory.keep(name, lost=True, unreachable=True)
            # under the lock: a session starting between would lose its lease
            self.harness_event(name, derivation.SESSION_ENDED, session=str(session))
