"""The effects a landed move carries out, in the order its row names them, and what a refused move tells its holder."""

import uuid
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING

from starpulse.actor.adapters.inbound.task_actor_shared import ACTOR, _lint_record, logger
from starpulse.actor.model.derivation import DONE_HELD
from starpulse.actor.model.effects import CLOSE_MILESTONE, PIN_ASSIGNEE, RELEASE_HOLDER, REQUEST_START, TELL_HOLDER
from starpulse.board.adapters.milestone_machine import CLOSED, MILESTONE
from starpulse.event_log import events as machine_events
from starpulse.event_log import start_requests
from starpulse.event_log.stream import Unavailable
from starpulse.pulls.adapters.inbound.task_memory import digest

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

#: What the task actor comments, and the wake it publishes, for a rule's refusal of a move into each lane that has its own
#: word; a move into any other lane is told as `_REFUSED`.
_REFUSALS = {"review": ("Review refused:", "REVIEW_REFUSED"), "done": (DONE_HELD, "DONE_REFUSED")}
_REFUSED = ("Move refused:", "REVIEW_REFUSED")


class EffectsMixin:
    def _carry_out(
        self: TaskActor,
        effects: Collection[str],
        name: str,
        target: str,
        *,
        heard_at: float | None,
        start: bool,
        answer: str,
        dispatch: tuple[str, bool, float] | None,
    ) -> None:
        """Run the effects of the move of `name` that landed in `target`, in the order its row names them: the release of
        a parked holder, then the pin of a dispatch, the launch of a session, the answer or the return it tells its holder,
        then the close of its milestone and, on a move to Done or Archived, the release of a task waiting on that milestone.
        The move itself, its comment and its dependencies are the write's own."""
        if RELEASE_HOLDER in effects:
            self._release_holder(name, target, heard_at)
        if (
            PIN_ASSIGNEE in effects and dispatch is not None
        ):  # a session was dispatched to the task: it holds it, and its answer wakes it
            self._sent_row(name, "session_pinned", (dispatch[0], "hold", dispatch[2]))
            self._hold(name, dispatch[0])
            if dispatch[1]:
                self._wake_answered(name)
        elif REQUEST_START in effects and start and self._launch is not None:  # the operator moved an unheld task in
            self._queue(name, lambda: self._send_launch(name))
        elif TELL_HOLDER in effects:
            if answer:
                self._queue(name, lambda: self._follow_answer(name, answer))
            else:
                self._notice(
                    self._returned,
                    name,
                    "was sent back but its holder was not told",
                    on_failure=lambda _error: self._lose(name, unreachable=True),
                )
        roles = self._feed.roles
        settled = roles.has("done", target) or roles.has("final", target)
        if (CLOSE_MILESTONE in effects or settled) and (
            milestone := (self._feed.titled([name]).get(name) or {}).get("milestone")
        ):
            if CLOSE_MILESTONE in effects:
                self._close_milestone(name, milestone)
            if settled:
                self.milestone_settled(milestone, name)

    def _release_holder(self: TaskActor, name: str, target: str, heard_at: float | None) -> None:
        """Tell the holder of a task released out of its wait to start: a task released to work is held busy until the hook
        runs, or a restart's, until answered (`_resume_dropped` reads it), and one not started is attended."""
        if heard_at is not None:
            lag = max(0.0, self._wall() - heard_at)
            self.metrics.park_release.observe(lag)
            logger.info("task actor: %s released to %s %.1f s after its event", name, target, lag)
        working = self._feed.roles.has("working", target)
        visit = uuid.uuid4().hex  # told apart from a later release of the task by its failure hook
        if working:
            self._memory.keep(name, released_visit=visit, **({"release_due": True} if self._log is not None else {}))
        self._tell_released(  # the hook is handed the lane it was released to, so it need not read a loaded board
            self._release if working else lambda task: self._released(task, target),
            name,
            visit if working else None,
        )

    def _tell_released(self: TaskActor, hook: Callable[[str], None], name: str, visit: str | None) -> None:
        self._notice(
            hook,
            name,
            "was released but its holder was not told",
            on_failure=None if visit is None else lambda error: self._attend_unstarted(name, visit, error),
        )

    def _close_milestone(self: TaskActor, name: str, milestone: str) -> None:
        """Publish `MILESTONE_CLOSED` when the move of `name` to Done left its milestone
        no open task, which the feed lists as any outside Done and Archived: a retro still open keeps the milestone open."""
        if any(state != self._feed.roles.done for state in self.in_milestone(milestone, name).values()):
            return
        if self._log is not None:
            machine_events.publish(MILESTONE, CLOSED, actor=ACTOR, run=milestone, log=self._log)
        if self._archive_milestone is not None and not (archived := self._archive_milestone(milestone)).ok:
            logger.warning("task actor: milestone %s was not archived: %s", milestone, archived.output)

    def _tell_refusal(self: TaskActor, name: str, target: str, refusal: str) -> bool:
        """Tell the live holder of `name` why a rule refused its move to `target`: comment the refusal on the task and wake
        the holder with it, once per refusal and pull request head. The move is tried again when the task's record or its
        pull request changes, so without the note and the wake a task whose move is refused sits in its lane with the reason
        only in the service log, and without a receipt of the wake each retry would wake the holder with the same line
        again. The receipt is of the note, which names the head, so a restart, a lane round trip or a refusal that
        returns does not repeat what the holder was told. False when no holder is alive and none was told: the caller
        moves the task to Needs attention. A told refusal stays put though its holder stopped, as the note promises."""
        agent = self._feed.task(name, lean=True)
        if agent is None:
            return False
        roles = self._feed.roles
        prefix, wake = next((each for lane, each in _REFUSALS.items() if roles.has(lane, target)), _REFUSED)
        reason = refusal.rstrip(".")
        heads = ", ".join(sorted(head[:12] for head in self._heads(agent).values()))
        note = (
            f"{prefix} {reason}. The task actor tries the move again when the task or its pull request changes; "
            f"do not retry it{f' (head {heads})' if heads else ''}"
        )
        told = digest(note) in self._memory.of(name).get("refusals_told", [])
        if not told and self._port.alive(name) is False:
            return False
        self._memory.keep(
            name, lint_held=digest(_lint_record(agent)), refused=note, hold=None
        )  # an edit that repairs it is a change
        if told:
            return True
        # the head goes in the wake too: without it a new head's line repeats the last one byte for byte
        if not self._wake_holder(name, wake, reason, **({"head": heads} if heads else {})):
            return True  # the wake and the note are both tried again on the next change
        self._memory.keep(name, refusals_told=[*self._memory.of(name).get("refusals_told", []), digest(note)])
        written = self._apply(name, {}, note)
        if not written.ok:
            logger.warning("task actor: the refusal of %s was not commented: %s", name, written.output)
        return True

    def _release(self: TaskActor, name: str) -> None:
        # The hook's return does not prove a session started (it may stop waiting on a start that later fails), and a
        # hook killed at its timeout does not prove none did (its start goes on without it), so the release stays owed
        # until one is heard, and the `session_lost` row resumes it once the start bound has passed. Parking on a timeout
        # would leave that session running on a Waiting task.
        try:
            live = self._session_live(name)
        except Unavailable as error:  # the latest rows are in the message server: the release waits for it, not fails
            logger.warning("task actor: the session of %s is unread, so its release is tried again: %s", name, error)
            visit = self._memory.of(name).get("released_visit")
            self._retry_later(
                name,
                lambda: self._tell_released(self._release, name, visit) if self._still_released(name, visit) else None,
            )
            return
        with self._lock:  # a notifier thread, and a memory write replaces the task's whole record
            admitted = self._memory.has(name, "admitted")
            self._memory.keep(name, admitted=None)  # the board counts the slot from here
        if not live and not admitted and not self._room(name, "resume", at_once=True):
            logger.info("task actor: %s is released and its session waits for room", name)
            return  # the `session_lost` row starts it, as the release is still owed
        try:
            self._released(name, self._feed.roles.working)
        except Exception as error:
            if self._cut_by_stop(error):  # still owed: the next start resumes it
                logger.warning("task actor: the release of %s is left for the next start: %s", name, error)
                return
            if not start_requests.transient(str(error)):
                with self._lock:  # a notifier thread, and a memory write replaces the task's whole record
                    self._memory.keep(name, release_due=None)
                raise
            logger.warning("task actor: the release of %s is unanswered, not failed: %s", name, error)
        with self._lock:
            owed = self._memory.has(name, "release_due")  # no SESSION_STARTED yet
        if owed:
            self._retry_later(name, lambda: self._release_unheard(name))

    def _release_unheard(self: TaskActor, name: str) -> None:
        with self._lock:
            if self._woke(name):  # a session at work answers the release, though it took no new prompt
                self._memory.keep(name, release_due=None)
                return
        self._lose(name)

    def _still_released(self: TaskActor, name: str, visit: str | None) -> bool:
        """Whether `name` is still in the working lane on the release `visit` made, so a retry or a failure hook of an
        earlier release does nothing for a task that has left it or been released again."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            return (
                agent is not None
                and agent["state"] == self._feed.roles.working
                and self._memory.of(name).get("released_visit") == visit
            )

    def _attend_unstarted(self: TaskActor, name: str, visit: str, error: Exception) -> None:
        with self._lock:
            if not self._still_released(name, visit):
                return
            self._fail_start(
                name,
                f"no session could be started for it: {error}",
                "left Waiting but no session started",
                "Start a session on it?",
                ("start it by hand", "rescope the task"),
                unstarted=True,
            )
