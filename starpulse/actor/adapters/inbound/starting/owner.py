"""The start of a Ready alert owner task: the actor's own, past the session cap, after its usage wait."""

from typing import TYPE_CHECKING, Any

from starpulse.actor.model import derivation
from starpulse.event_log.asks import start_requests

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor


def waits_on_its_sender(row: dict[str, Any]) -> bool:
    """Whether the waiting start `row` is an owner task's: a pick that takes no slot, so its sender judges the wait."""
    return row["verb"] == "pick" and not row["slot"]


class OwnerStartMixin:
    def _init_owner(self, alert_prefix: str | None) -> None:
        #: The label prefix of an alert's owner task; None starts none.
        self._alert_prefix = alert_prefix

    def _owns_alert(self: TaskActor, agent: dict[str, Any]) -> bool:
        prefix = self._alert_prefix
        return prefix is not None and any(label.startswith(prefix) for label in agent["labels"])

    def _owner_ready(self: TaskActor, agent: dict[str, Any]) -> None:
        """Keep the start of an alert owner task that is Ready, once for each visit to the lane: a pick that takes no
        slot, which the scheduler leaves out of Ready work."""
        if self._state is None or agent["state"] != self._feed.roles.ready or not self._owns_alert(agent):
            return
        name = agent["id"]
        if not agent["workable"] or self._memory.of(name).get("owner_started") == derivation.entered(agent):
            return
        row = start_requests.waiting_of(self._state, name)
        if row is not None and waits_on_its_sender(row):
            return
        start_requests.wait(self._state, name, {"verb": "pick", "at": self._wall(), "slot": False, "dimension": ""})
        self._queue(name, lambda: self._send_pick(name))

    def _owner_due(self: TaskActor, name: str, agent: dict[str, Any]) -> bool:
        """Whether the waiting owner start may be sent now; one that may not is left waiting, or withdrawn
        once the task left Ready or this visit already had its session."""
        stale = agent["state"] != self._feed.roles.ready or agent.get("frozen")
        if stale or self._memory.of(name).get("owner_started") == derivation.entered(agent):
            self._stop_waiting(name)
            return False
        refused = None if self._capacity is None else self._capacity.refused(name, slot=False)
        if refused is None or refused[0] != "accounts":
            return True
        self._await_headroom(refused[0])
        return False  # `capacity_changed` sends it once an account has room
