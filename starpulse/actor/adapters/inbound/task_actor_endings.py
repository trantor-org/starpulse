"""A holder's end: its lane entry, its session's end and reap, its pin and its lease."""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from starpulse.actor.adapters.inbound.task_actor_shared import _LEASE, _REAP, _STARTED, _unpinned_why, logger
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.event_log import session_tasks
from starpulse.event_log.kept import keep_entry, load_map

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
lazy from starpulse.sessions.identity import conversation, current, holds

#: Seconds before each rerun of a failed end: bounded, so a down hc gets a few reaps rather than a launch every minute.
END_RETRY_S = (60.0, 300.0, 900.0, 1800.0)
#: The map of the `state` bucket keeping when each task's closed-lane end last launched, so a worker start's catch-up
#: skips a settle that end already answered.
_ENDED = "task-actor.ended"


class EndingsMixin:
    def lane_entered(self: TaskActor, name: str, lane: str) -> None:
        """A task entered `lane`: its holder's session ends when the lane is one of `end_lanes`, which the reaper does once
        the session is idle; a session busy now is ended by its `settled_idle` row when it settles."""
        with self._lock:  # the board's read of the same move runs `_end_entered` under it
            self._end_entered(name, lane)
            unheld = lane == self._feed.roles.attention and self._unheld(name)
        if unheld:  # whatever moved it there, the operator's answer needs a session to land in
            self._queue(name, lambda: self._lose(name, resumed=None))  # a start an earlier lane awaited is moot
        if lane != self._feed.roles.working:  # In Progress counts it; any other lane runs no start of it
            self._give_back(name)

    def _end_entered(self: TaskActor, name: str, lane: str) -> None:
        """End `name`'s session for its entry into `lane` once, from the lane event or the board's read of the move: an
        end the event queued is lost at a stop, and a board that read the move late (its fold degraded) still ends it."""
        if lane != self._feed.roles.attention:
            self._memory.keep(name, reopened=None)  # a later visit's session is reopened afresh
        if lane not in self._end_lanes:
            self._memory.keep(name, entered_end=None, parked_by=None)
            self._endings.retries.pop(name, None)
            self._endings.cancelled[name] += 1
        elif self._memory.of(name).get("entered_end") != lane:
            self._memory.keep(name, entered_end=lane)
            self._spend_park(name)
            self._end_session(name, lane)

    def _spend_park(self: TaskActor, name: str) -> None:
        """Mark the park the actor wrote as entered: the next lane entry is a move of someone else's, which drops it."""
        if parked := self._memory.of(name).get("parked_by"):
            self._memory.keep(name, parked_by=None if len(parked) > 2 else [*parked, "entered"])

    def _end_closed(self: TaskActor, name: str) -> None:
        """A holder of `name` settled or ended while the task sits in a closed lane: end its session."""
        if lane := derivation.closed_lane(self._port, name, self._end_lanes):
            self._end_session(name, lane)
        else:
            self._endings.retries.pop(name, None)
            self._endings.cancelled[name] += 1
            self._memory.keep(name, stop_end=None)

    def _end_session(self: TaskActor, name: str, lane: str) -> None:
        """Run the end hook, given the lane the task sits in so a reap that cannot read it ends the session all the same."""
        end = self._end
        if end is None:
            return
        cancelled = self._endings.cancelled[name]

        def run() -> None:
            with self._lock:
                turn = self._endings.turns[name]
            with turn:
                launch()

        def launch() -> None:
            with self._lock:
                self._memory.keep(name, stop_end=None)
                if self._endings.cancelled[name] != cancelled:
                    return  # the task left its closed lane since this end was queued: its session is not the lane's to end
            at = time.time()  # a settle after the launch is the kept session's next one, which ends it then
            try:
                ended = end(name, lane)
            except Exception:
                logger.exception("task actor: %s's closed-lane end failed", name)
                ended = False
            self._end_again(name, ended)
            if ended:
                logger.info("task actor: %s's closed-lane end launched from %s", name, lane)
                self._end_launched(name, at)

        self._queue(name, lambda: self._endings.put(run))  # in the task's hook order, then off the hook threads

    def _end_again(self: TaskActor, name: str, ended: bool) -> None:
        """Arm the rerun of a failed end on `END_RETRY_S`, while it has a step left; an end that succeeded clears it. The
        rerun ends the session only while the task still sits in a closed lane."""
        with self._lock:
            if ended:
                self._endings.retries.pop(name, None)
                return
            tries = self._endings.retries.get(name, 0)
            if tries >= len(END_RETRY_S):
                logger.warning(
                    "task actor: %s's closed-lane end failed %d times; its next settle runs it", name, tries + 1
                )
                self._endings.retries.pop(name, None)
                return
            self._endings.retries[name] = tries + 1
        self._deadlines.arm(_REAP + name, self._wall() + END_RETRY_S[tries])

    def _kept_ends(self: TaskActor) -> dict[str, float]:
        try:
            return load_map(self._state, _ENDED) if self._state is not None else {}
        except Exception:  # an unreadable bucket holds no mark: a settle the end answered may run once more
            logger.warning("task actor: the kept end launches were not read", exc_info=True)
            return {}

    def _end_launched(self: TaskActor, name: str, at: float) -> None:
        """Keep `at` as `name`'s last end launch, dropping the marks of tasks `closed` no longer names."""
        keep = {*self.closed(), name}
        try:  # kept before it shows, so a mark `answered_since` reads survives a restart
            if self._state is not None:
                keep_entry(self._state, _ENDED, name, at)
                for gone in set(self._endings.launched) - keep:
                    keep_entry(self._state, _ENDED, gone, None)
        except Exception:
            logger.warning("task actor: %s's end launch was not kept", name, exc_info=True)
        with self._lock:
            self._endings.launched = {task: when for task, when in self._endings.launched.items() if task in keep} | {
                name: at
            }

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
        self._link_holder(name, session)
        return True

    def _link_holder(self: TaskActor, name: str, session: str) -> None:
        """Link `session`, which `name` accepted, and make its row the live one unless the task records another holder."""
        self._hold(name, session)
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
                    return  # a hibernated session sleeps: its task still names it and keeps its link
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
            self._hold(name, None)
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
