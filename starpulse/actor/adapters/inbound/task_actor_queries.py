"""What the scheduler and the views ask the task actor about a task's lane and session."""

from typing import TYPE_CHECKING

from starpulse.actor.adapters.inbound.task_actor_shared import _STOPPED
from starpulse.actor.model import derivation
from starpulse.board.adapters.holder_idle import HARNESS_MACHINE
from starpulse.harness.model.harness import WOKE

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor


class QueriesMixin:
    def working(self: TaskActor) -> list[str]:
        """The open tasks in the working or attention lane, whose holders `follow_holder_idle` checks for a settle or an end
        while down."""
        roles = self._feed.roles
        with self._lock:
            return [
                agent["id"] for agent in self._feed.open_tasks(()) if agent["state"] in (roles.working, roles.attention)
            ]

    def reviewing(self: TaskActor) -> list[str]:
        """The open tasks in the review lane, whose holders `follow_holder_idle` checks for an end while down."""
        with self._lock:
            return [agent["id"] for agent in self._feed.open_tasks(()) if agent["state"] == self._review]

    def parked(self: TaskActor) -> list[str]:
        """The tasks the feed holds in the attention or done lane, and the Done tasks archived in the last day (the board
        archives a task as it completes, so none sits open in Done), which `follow_holder_idle` reads as parked when a
        move into the working lane is the first it hears of them: a reopen from Done after a restart resumes its holder.
        A release from Waiting resumes through the actor's own release wake."""
        roles = self._feed.roles  # the feed alone: read at the follower's start, never waiting on the actor's indexing
        open_ = [agent["id"] for agent in self._feed.open_tasks(()) if agent["state"] in (roles.attention, roles.done)]
        return open_ + self._feed.settled_ids()

    def parked_since(self: TaskActor) -> dict[str, float]:
        """The tasks in the attention lane, with when each entered it: `follow_holder_idle` reads a dispatch published since
        as one the actor may not have heard."""
        feed = self._feed
        return {
            agent["id"]: agent["entered"]
            for agent in feed.open_tasks(("entered_on",))
            if agent["state"] == feed.roles.attention
        }

    def closed(self: TaskActor) -> list[str]:
        """The open tasks in an `end_lanes` lane but Ready, and, when `archived` is one, the tasks archived from any lane in
        the last day (by archive time, which an edit to an archived task never moves), whose holders `follow_holder_idle`
        checks for a settle while down, so a move into the lane that the actor missed still ends the session."""
        ready = self._feed.roles.ready
        with self._lock:
            open_ = [
                agent["id"]
                for agent in self._feed.open_tasks(())
                if agent["state"] in self._end_lanes and agent["state"] != ready
            ]
            return open_ + (
                sorted(self._feed.archived_today_ids()) if self._feed.roles.final in self._end_lanes else []
            )

    def unstarted(self: TaskActor) -> list[str]:
        """The open tasks in the ready lane, whose dispatch `follow_holder_idle` replays when the actor was down for it."""
        roles = self._feed.roles
        with self._lock:
            return [agent["id"] for agent in self._feed.open_tasks(()) if agent["state"] == roles.ready]

    def answered_since(self: TaskActor, name: str, at: float) -> bool:
        """Whether the holder was nudged, or its closed-lane end launched, at or after `at`: a settle then (the Stop hook's
        second turn, which ends before the first settle's nudge returns) is answered by that nudge, and a second would wake
        the session twice; a settle before an end is answered by it, the busy session it kept settling again once idle. A
        nudge answers only an In Progress task and an end only any other: an end launched late for a lane the task has
        left answers none of its working settles. The kept times answer across a restart."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            working = agent is not None and agent["state"] == self._feed.roles.working
            answered = self._memory.of(name).get("nudged") if working else self._endings.launched.get(name)
            return (answered or 0.0) >= at

    def _woke(self: TaskActor, name: str) -> bool:
        """Whether `name`'s holder is at work: this actor heard a wake after its last settle or end, which the read model
        may not have folded yet, or the session record's newest event, a stop included, woke it after that settle or end."""
        if self._memory.has(name, "at_work"):
            return True
        trail = (self._feed.machine_task(HARNESS_MACHINE, name) or {}).get("trail") or []
        heard = self._session_of(name)
        closed = heard.at if heard and heard.event in (derivation.SESSION_SETTLED, derivation.SESSION_ENDED) else 0.0
        return bool(trail) and trail[-1]["event"] in WOKE and trail[-1]["at"] > closed

    def _mid_turn(
        self: TaskActor, name: str, woken: frozenset[str] = WOKE, passed: frozenset[str] = frozenset({_STOPPED})
    ) -> bool:
        # a stop apart, as `follow_holder_idle` reads it: a reply exported mid-turn stops too, and a real end settles
        # the newest by event time: a start may be stored after a later-timed settle
        trail = (self._feed.machine_task(HARNESS_MACHINE, name) or {}).get("trail") or []
        heard = (step for step in reversed(trail) if step["event"] not in passed)
        return max(heard, key=lambda step: step["at"], default={"event": ""})["event"] in woken
