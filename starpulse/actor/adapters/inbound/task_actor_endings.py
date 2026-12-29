"""A holder's lane entry, its pin and the end of its lease."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from starpulse.actor.adapters.inbound.task_actor_shared import _LEASE, _STARTED, _unpinned_why, logger
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.event_log.sessions import tasks as session_tasks

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
lazy from starpulse.sessions.identity import conversation, current, holds


class EndingsMixin:
    def lane_entered(self: TaskActor, name: str, lane: str) -> None:
        """A task entered `lane`: a parked one with no running session gets one, and any lane but In Progress gives back
        the start its holder held. No lane ends a session: the owner's policy does."""
        with self._lock:
            self._forget_reopened(name, lane)
            unheld = lane == self._feed.roles.attention and self._unheld(name)
        if unheld:  # whatever moved it there, the operator's answer needs a session to land in
            self._queue(name, lambda: self._lose(name, resumed=None))  # a start an earlier lane awaited is moot
        if lane != self._feed.roles.working:  # In Progress counts it; any other lane runs no start of it
            self._give_back(name)

    def _forget_reopened(self: TaskActor, name: str, lane: str) -> None:
        if lane != self._feed.roles.attention:
            self._memory.keep(name, reopened=None)  # a later visit's session is reopened afresh

    def _pin(self: TaskActor, name: str, session: str, kind: str, again: Callable[[], None] | None = None) -> bool:
        """Pin `session` as the holder of `name`, which keeps its lane (`kind` `hold` adopts the holder it has); False when
        the board's lock held the write up, which then runs `again` after its backoff."""
        with self._lock:
            if kind != "rebind":
                self._deadlines.arm(_STARTED + name, self._wall() + self._limits.attach_s)
            if kind != "hold":
                session_tasks.taken(self._feed.engine, name, session)  # first, so the write's change names it
                comment = f"{derivation.DISPATCHED_NOTE} {session} holds it."
                written = self._apply(name, {"assignee": session}, comment, again=again, session=session)
                if not written.ok:
                    logger.warning(
                        "task actor: a dispatch of %s to %s was not pinned: %s", session, name, written.output
                    )
                    self._memory.keep(name, unpinned=_unpinned_why(written))
                    return not written.transient
        self._take_row(name, session)
        return True

    def _take_row(self: TaskActor, name: str, session: str) -> None:
        """Make the row of `session`, which `name` accepted, the live one unless the task records another holder."""
        if self._feed.recorded_assignee(name) in ("", session):
            session_tasks.taken(self._feed.engine, name, session)

    def _end_lease(
        self: TaskActor, name: str, session: str, *, replaced: bool = False, unanswered: bool = False
    ) -> None:
        """The harness ended `session`: the task keeps its lane, since started work never returns to Ready. An end in
        any lane but Waiting is a fault (the lane table of the One Session Record ADR), not a state to design for, so
        each cause is to be removed, and until then the end clears the holder rather than leave the board naming a dead
        session; a resume needs none, since it reopens the thread the session record names. Only a task in Waiting
        keeps the holder, whose session hibernated, a sleep herdr resumes. Any other end first keeps the holder for the
        start bound, as `/branch` ends the old id before the new one appears: `unanswered` is that bound passed with no
        start, and a dispatch that `replaced` the session waits for none. The stop of a restart (`_restart_checkpoint`)
        keeps the lease and starts nothing: the client resumes the same session itself, so its end, sent twice included,
        is dropped until that session starts, and the session has its one resume anew. One not started within the start
        bound loses the lease (`_restart_unstarted`)."""

        with self._lock:
            row = self._read(name) or {}
            # rows ended by a release whose write failed leave only the record naming the holder
            holder = str(row.get("assignee") or self._feed.recorded_assignee(name))
            continuation = self._feed.continuation(name)
            if not holds(holder, session, continuation):
                return
            others = (each for each in conversation(holder, continuation) if each != session)
            if any(current().live(each) for each in others):  # the holder's conversation still runs
                return
            if self._memory.has(name, "restarting"):  # the restart's end, sent again
                return
            if self._restart_checkpoint(name):
                self._restart_began(name, session)
                return
            if not unanswered:  # the end's own lane judged it: a task parked since is no hibernation
                if (
                    self._feed.roles.keyed(row.get("status")) == self._port.roles.waiting
                ):  # the record, which the feed may trail
                    return  # a hibernated session sleeps: its task still names it
                if not replaced:
                    if not self._memory.has(name, "ending"):  # an end reported twice keeps the first one's bound
                        self._memory.keep(name, ending=session)
                        self._deadlines.arm(_LEASE + name, self._wall() + self._limits.attach_s)
                    return
            # the row ends first, so the change the write publishes already reads the task as free
            session_tasks.released(self._feed.engine, name, holder)
            written = self._apply(
                name,
                {"assignee": ""},
                "",
                again=lambda: self._end_lease(name, session, replaced=replaced, unanswered=unanswered),
            )
        if written.ok:
            session_tasks.released(self._feed.engine, name)
        else:
            logger.warning("task actor: the lease of %s on %s was not ended: %s", session, name, written.output)

    def _end_unanswered(self: TaskActor, name: str) -> None:
        """The start bound on an ended holder's next conversation fell with none heard: the lease ends, and the loss held
        meanwhile is answered."""
        with self._lock:
            if session := self._memory.of(name).get("ending"):
                self._memory.keep(name, ending=None)
                self._end_lease(name, str(session), unanswered=True)
                self.touch([TaskTouched(name, Trigger.ON_IDLE, "holder lost")])
