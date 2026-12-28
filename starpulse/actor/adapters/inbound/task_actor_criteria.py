"""The task actor meets each event criterion as its machine's events reach the task, and a render approval as a merge
the operator made or asked for does."""

from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor_shared import logger
from starpulse.actor.model import met as criteria
from starpulse.pulls.adapters.outbound.pull_requests import landed

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor


class CriteriaMixin:
    def _meet_criteria(self: TaskActor, agent: dict[str, Any]) -> bool:
        """Check each event criterion and render approval of `agent` now met, storing what met it; say whether one was.
        A task waits for every pull request it delivers, else for every one it cites, as another task's delivery may
        stand for its own."""
        if agent.get("frozen") or not criteria.awaits(agent, approval=self._feed.render_approval):
            return False
        name, roles = agent["id"], self._feed.roles
        events = self._feed.task_events(name)
        found = criteria.met(
            agent,
            events,
            (self._feed.machine_task(criteria.PULLS, name) or {}).get("trail", ()),
            {url: self._record(url) for url in agent["delivered"] or agent["prs"]},
            criteria.opened(events.get("board", ()), agent["created"], (roles.done, roles.final)),
            lambda record: landed(self._store, record),
            self._merge_label,
            approval=self._feed.render_approval,
        )
        if not found:
            return False
        written = self._edit_or_owe(name, {"met": found}, "")
        if not written.ok:
            logger.warning("task actor: the met criteria of %s were not written: %s", name, written.output)
        return written.ok
