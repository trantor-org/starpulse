"""A holder's end: its lane entry, its session's end and reap, its pin and its lease."""

import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from typing import TYPE_CHECKING

from starpulse.actor.adapters.inbound import task_actor_shared as shared
from starpulse.actor.adapters.inbound.task_actor_shared import _REAP, _STARTED, _unpinned_why, logger
from starpulse.actor.model import derivation
from starpulse.board.model.writes import Written
from starpulse.event_log.kept import keep_entry, load_map

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
lazy from starpulse.sessions.identity import same_session

#: Seconds before each rerun of a failed end: bounded, so a down hc gets a few reaps rather than a launch every minute.
END_RETRY_S = (60.0, 300.0, 900.0, 1800.0)
#: The map of the `state` bucket keeping when each task's closed-lane end last launched, so a worker start's catch-up
#: skips a settle that end already answered.
_ENDED = "task-actor.ended"


class EndingsMixin:
    def _init_endings(self) -> None:
        #: The failed ends each closed-lane task's `reap:` deadline has run again, cleared by an end that succeeds.
        self._end_retries: dict[str, int] = {}
        #: Per task, how often it left its closed lane: an end queued before one is skipped when it runs.
        self._end_cancelled: Counter[str] = Counter()
        self._end_turns: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)

    def lane_entered(self: TaskActor, name: str, lane: str) -> None:
        """A task entered `lane`: its holder's session ends when the lane is one of `end_lanes`, which the reaper does once
        the session is idle; a session busy now is ended by its `settled_idle` row when it settles."""
        with self._lock:  # the board's read of the same move runs `_end_entered` under it
            self._end_entered(name, lane)
            unheld = lane == self._feed.roles.attention and self._port.holder_gone(name)
        if unheld:  # whatever moved it there, an operator's answer needs a session to land in
            self._queue(name, lambda: self._lose(name, entered=True))

    def _end_entered(self: TaskActor, name: str, lane: str) -> None:
        """End `name`'s session for its entry into `lane` once, from the lane event or the board's read of the move: an
        end the event queued is lost at a stop, and a board that read the move late (its fold degraded) still ends it."""
        if lane not in self._end_lanes:
            self._entered_end.pop(name, None)
            self._end_retries.pop(name, None)
            self._end_cancelled[name] += 1
        elif self._entered_end.get(name) != lane:
            self._entered_end[name] = lane
            self._end_session(name, lane)

    def _end_closed(self: TaskActor, name: str) -> None:
        """A holder of `name` settled or ended while the task sits in a closed lane: end its session."""
        if lane := derivation.closed_lane(self._port, name, self._end_lanes):
            self._end_session(name, lane)
        else:
            self._end_retries.pop(name, None)
            self._end_cancelled[name] += 1
            self._stop_ends.discard(name)

    def _end_session(self: TaskActor, name: str, lane: str) -> None:
        """Run the end hook, given the lane the task sits in so a reap that cannot read it ends the session all the same."""
        end = self._end
        if end is None:
            return
        cancelled = self._end_cancelled[name]

        def run() -> None:
            with self._lock:
                turn = self._end_turns[name]
            with turn:
                launch()

        def launch() -> None:
            with self._lock:
                self._stop_ends.discard(name)
                if self._end_cancelled[name] != cancelled:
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

        self._queue(name, lambda: self._ends.put(run))  # in the task's hook order, then off the hook threads

    def _run_ends(self: TaskActor) -> None:
        while (run := self._ends.get()) is not None:
            run()

    def _end_again(self: TaskActor, name: str, ended: bool) -> None:
        """Arm the rerun of a failed end on `END_RETRY_S`, while it has a step left; an end that succeeded clears it. The
        rerun ends the session only while the task still sits in a closed lane."""
        with self._lock:
            if ended:
                self._end_retries.pop(name, None)
                return
            tries = self._end_retries.get(name, 0)
            if tries >= len(END_RETRY_S):
                logger.warning(
                    "task actor: %s's closed-lane end failed %d times; its next settle runs it", name, tries + 1
                )
                self._end_retries.pop(name, None)
                return
            self._end_retries[name] = tries + 1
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
                for gone in set(self._ended) - keep:
                    keep_entry(self._state, _ENDED, gone, None)
        except Exception:
            logger.warning("task actor: %s's end launch was not kept", name, exc_info=True)
        with self._lock:
            self._ended = {task: when for task, when in self._ended.items() if task in keep} | {name: at}

    def _pin(self: TaskActor, name: str, session: str, kind: str, again: Callable[[], None] | None = None) -> bool:
        """Pin `session` as the holder of `name`, which keeps its lane (`kind` `hold` adopts the holder it has); False when
        the board's lock held the write up, which then runs `again` after its backoff."""
        with self._lock:
            if kind != "rebind":
                self._deadlines.arm(_STARTED + name, self._wall() + shared._START_BOUND_S)
            if kind != "hold":
                comment = f"{derivation.DISPATCHED_NOTE} {session} holds it."
                written = self._apply(name, {"assignee": session}, comment, again=again, session=session)
                if not written.ok:
                    logger.warning(
                        "task actor: a dispatch of %s to %s was not pinned: %s", session, name, written.output
                    )
                    self._unpinned[name] = _unpinned_why(written)
                    return not written.transient
        self._hold(name, session)
        self._park_on_covering(name)
        return True

    def _end_lease(self: TaskActor, name: str, session: str) -> None:
        """The harness ended `session`: the task keeps its lane, since started work never returns to Ready. An end in
        any lane but Waiting is a fault (the lane table of the One Session Record ADR), not a state to design for, so
        each cause is to be removed, and until then the end clears the holder rather than leave the board naming a dead
        session; a resume needs none, since it reopens the thread the session record names. Only a task in Waiting
        keeps the holder, whose session hibernated, a sleep herdr resumes. The stop of a restart (`_restart_checkpoint`)
        keeps the lease and starts nothing: the client resumes the same session itself, so its end, sent twice included,
        is dropped until that session starts, and the session has its one resume anew. One not started within the start
        bound loses the lease (`_restart_unstarted`)."""

        with self._lock:
            row = self._read(name) or {}
            holder = str(row.get("assignee") or "")
            if not same_session(holder, session):
                return
            if self._memory.has(name, "restarting"):  # the restart's end, sent again
                return
            agent = self._feed.task(name, lean=True)
            if agent is not None and (checkpoint := self._restart_checkpoint(name, agent)):
                self._restart_began(name, session, checkpoint)
                return
            if (
                self._feed.roles.keyed(row.get("status")) == self._port.roles.waiting
            ):  # the record, which the feed may trail
                written = Written(True, name)  # a hibernated session sleeps: its task still names it
            else:
                written = self._apply(
                    name,
                    {"assignee": ""},
                    "",
                    again=lambda: self.harness_event(name, derivation.SESSION_ENDED, session=session),
                )
        if written.ok:
            self._hold(name, None)
        else:
            logger.warning("task actor: the lease of %s on %s was not ended: %s", session, name, written.output)
