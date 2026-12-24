"""The fold of one `machine:events` entry into its machine's task row: the machine's transition table decides the state,
and the trail keeps the task's latest steps."""

from collections.abc import Mapping
from functools import cached_property
from itertools import takewhile, zip_longest
from typing import Any

from pydantic import ValidationError
from pydantic_core import from_json, to_json

from starpulse.contracts.adapters import MachineEvent, TaskKeys
from starpulse.contracts.signals import QUIETED, trails
from starpulse.contracts.stamps import utc
from starpulse.event_log.store.event_store import UUID
from starpulse.machine_engine.model.transitions import Table, tables

#: How many of a task's latest steps travel with it, so a page that connected after several steps can still walk each one.
TRAIL = 12
#: A machine a third party moves (`source`) keeps more: its history is the data the task view totals, not a recent-steps strip.
TRAIL_SOURCED = 120
#: The steps a reader needs past the cap, each event's newest: a task's harness dispatch, start and end, kept as the log's
#: latest-event rows kept them, and its delivery run's start and finish, which say whether one ever ran and still is.
PINNED = frozenset({"SESSION_DISPATCHED", "SESSION_STARTED", "SESSION_ENDED", "DELIVER_STARTED", "DELIVER_FINISHED"})
#: A step's fields a list sends, in the order a stored trail names them.
STEP_FIELDS = ("state", "event", "at", "id")


def _cut(trail: list[dict], cap: int) -> list[dict]:
    """The newest `cap` steps, and from those the cap cut off the newest step of each pinned event and the step that
    entered the state the task is in, which times its stay there. A pinned step of an earlier stay in that state can
    come to read as its start once the steps between are cut; the phase machine has no pinned event."""
    kept, older = trail[-cap:], trail[:-cap]
    seen = {step["event"] for step in kept}
    pinned = {step["event"]: index for index, step in enumerate(older) if step["event"] in PINNED - seen}
    stayed = takewhile(lambda step: step["state"] == trail[-1]["state"], reversed(trail))
    entry = len(trail) - sum(1 for _ in stayed)
    past = sorted({*pinned.values(), entry} if entry < len(older) else pinned.values())
    return [*sorted((older[index] for index in past), key=lambda step: step["at"]), *kept]


def title_of(machine: str, task: str) -> str:
    """What names a machine's row: its task, or the machine for a session id, which never names one."""
    return machine if UUID.fullmatch(task) else task


def columns_of(agent: Mapping[str, Any]) -> dict[str, Any]:
    """The `machine_tasks` columns that hold an agent but for its machine, state and subject, which name rows by id; the
    task's own details are not stored."""
    trail = agent["trail"]
    return {
        "steps": agent["steps"],
        "active_on": utc(agent["active"]),
        "trail": to_json([{field: step.get(field) for field in STEP_FIELDS} for step in trail]).decode(),
        "step_data": [step.get("data") for step in trail] if any("data" in step for step in trail) else None,
    }


def agent_of(machine: str, task: str, row: Any) -> dict[str, Any]:
    """The agent a machine's stored row places `task` as: a step with no `id` or data names neither."""
    trail = from_json(row.trail)
    for step, data in zip_longest(trail, row.step_data or []):
        if step["id"] is None:
            del step["id"]
        if data:
            step["data"] = data
    return _agent(machine, task, row.state, row.steps, trail, row.active_on.timestamp())


def _agent(machine: str, task: str, state: str, steps: int, trail: list[Any], active: float) -> dict[str, Any]:
    return {
        "id": task,
        "title": title_of(machine, task),
        "model": "",
        "task": task,
        "state": state,
        "steps": steps,
        "trail": trail,
        "active": active,
    }


def event_of(fields: Mapping[str, Any]) -> MachineEvent | None:
    """The machine event an entry's fields hold, or None for one that is not a machine event of the contract."""
    try:
        return MachineEvent.model_validate(fields)
    except ValidationError:
        return None


class Placer:
    """Places a machine event on the task it moved, given the task's agent as the machine last placed it (None if none).

    With `keys`, an event whose task is not a key of that scheme places nothing; a run is no task key, so `keys` leaves it be.
    `drawn` are the machines the page draws; an event for any other machine places nothing.
    """

    def __init__(self, drawn: Mapping[str, dict], keys: TaskKeys | None = None) -> None:
        self._keys = keys
        self._drawn = drawn
        self._sourced = {name: bool(machine.get("source")) for name, machine in drawn.items()}
        self._trail = {name: TRAIL_SOURCED if sourced else TRAIL for name, sourced in self._sourced.items()}

    @cached_property
    def _tables(self) -> dict[str, Table]:
        """Built at the first event: most placers never place one."""
        return tables(self._drawn)

    def place(self, before: dict | None, event: MachineEvent) -> tuple[str, str, dict] | None:
        """The (machine, task, agent) the event leaves, or None when it places nothing, as a harness event exported after
        the session went quiet or ended does (`trails`)."""
        flow, run = event.machine, event.run
        task = event.task or run
        table = self._tables.get(flow)
        if task is None or table is None or run is None and self._keys is not None and not self._keys.matches(task):
            return None
        if flow == "harness" and before:
            quieted = max((step["at"] for step in before["trail"] if step["event"] in QUIETED), default=None)
            ended = max((step["at"] for step in before["trail"] if step["event"] == "SESSION_ENDED"), default=None)
            if trails(event.event, event.time, quieted, ended):
                return None
        if event.event_id and before and any(step.get("id") == event.event_id for step in before["trail"]):
            return None  # an event the stream acked appends again when sent again; its step is placed already
        state = table.target(before["state"] if before else None, event.event)
        if state is None:
            return None
        step = {"state": state, "event": event.event, "at": event.time} | ({"data": event.data} if event.data else {})
        if self._sourced[flow]:
            # a third party's step names its subject (a CI step, the pull request) for readers
            step["id"] = event.event_id
        trail = [*(before["trail"] if before else []), step]
        steps = (before["steps"] if before else 0) + 1
        agent = _agent(flow, task, state, steps, _cut(trail, self._trail[flow]), event.time)
        return flow, task, agent | ({"gone": True} if flow == "harness" and state == "ended" and not event.task else {})
