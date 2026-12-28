"""A Waiting task's `milestone` Start Criterion, kept as dependencies on the other tasks of the milestone."""

from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor_shared import logger
from starpulse.board.model import start_criteria
from starpulse.event_log.tasks.incident_scope import dependency_closure

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

#: The actor memory of a follower: its `milestone` and the `tasks` of it the follower depends on, until it leaves Waiting.
LINKED = "milestone_linked"


class MilestoneLinksMixin:
    def link_milestone(self: TaskActor, milestone: str) -> None:
        """Bring the dependencies of each Waiting task following `milestone` up to date: add the tasks in it that they
        lack and drop the linked ones that left it. The first dependency replaces the unmet milestone Start Criterion,
        and the last linked one to go restores it, in the same write."""
        with self._lock:
            members = self.in_milestone(milestone, "")
            for name, state in members.items():
                if state == self._feed.roles.waiting and (agent := self._feed.task(name, lean=True)):
                    self._link_follower(name, agent, milestone, members)

    def _link_follower(
        self: TaskActor, name: str, agent: dict[str, Any], milestone: str, members: dict[str, str]
    ) -> None:
        wanted = milestone.casefold()
        criteria = agent["start_criteria"]
        unmet = start_criteria.waits(criteria)
        rules = [
            each for each in unmet if each["kind"] == start_criteria.MILESTONE and each["subject"].casefold() == wanted
        ]
        memory = self._memory.of(name).get(LINKED) or {}
        linked = set(memory.get("tasks", ())) if memory.get("milestone") == wanted else set()
        if not rules and memory.get("milestone") != wanted:
            return
        held = {self._feed.current_id(each.split("#")[0]): each for each in agent["dependencies"]}
        gone = {other for other in linked & held.keys() if other not in members and self._left(other, wanted)}
        # a task that waits on the follower is left out, as it would close a cycle
        joined = [
            other
            for other in members
            if other != name and other not in held and name not in dependency_closure(other, self._dependencies_of)
        ]
        following = sorted((held.keys() & (members.keys() | linked)) - gone | set(joined))
        if not following and not gone and rules:
            return
        self._memory.keep(name, **{LINKED: {"milestone": wanted, "tasks": following}})
        if not joined and not gone:
            return
        dependencies = [each for other, each in held.items() if other not in gone] + joined
        changes: dict[str, Any] = {"dependencies": dependencies}
        if rules and dependencies:
            kept = changes["startCriteria"] = [each for each in criteria if each not in rules]
            if not any(each["kind"] == start_criteria.MILESTONE for each in kept):  # no list names the kind to replace
                changes[start_criteria.DROP_WAITS] = [start_criteria.MILESTONE]
        elif not rules and not following:
            changes["startCriteria"] = [
                *criteria,
                {"id": "milestone", "kind": start_criteria.MILESTONE, "subject": milestone},
            ]
        said = [f"Waits on {', '.join(joined)}, in {milestone}."] if joined else []
        said += [f"No longer waits on {', '.join(sorted(gone))}, which left {milestone}."] if gone else []
        written = self._apply(name, changes, " ".join(said), again=lambda: self.link_milestone(milestone))
        if not written.ok:
            self._memory.keep(name, **{LINKED: memory or None})  # nothing was written, so the next pass must see `gone`
            logger.warning("task actor: the milestone dependencies of %s were not written: %s", name, written.output)
            self._refused_by(written)

    def _left(self: TaskActor, name: str, milestone: str) -> bool:
        """Whether the open task `name` is in another milestone than `milestone` or in none; an archived one stays."""
        agent = self._feed.task(name, lean=True)
        return agent is not None and agent["milestone"].casefold() != milestone

    def _dependencies_of(self: TaskActor, name: str) -> list[str]:
        """What `name` depends on, read now, so a dependency written a moment ago counts."""
        agent = self._feed.task(name, lean=True)
        return [self._feed.current_id(each.split("#")[0]) for each in agent["dependencies"]] if agent else []
