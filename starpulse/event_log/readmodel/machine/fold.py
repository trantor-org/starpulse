"""A machine's row for a task or run, read back, and the fold of one `machine:events` entry into it, which the Rust
rules (`_starpulse_events`) make of the machines a caller draws."""

from collections.abc import Mapping
from functools import cached_property
from itertools import zip_longest
from typing import Any

import _starpulse_events
from pydantic import ValidationError
from pydantic_core import from_json, to_json

from starpulse.contracts.events.adapter_records import MachineEvent, TaskKeys
from starpulse.contracts.sessions.signals import QUIETED, trails
from starpulse.contracts.values.state_values import Role
from starpulse.event_log.store.event_store import UUID
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.machine_engine.model.transitions import Table

#: How many of a task's latest steps travel with it, so a page that connected after several steps can still walk each one.
TRAIL = _starpulse_events.TRAIL
#: A machine a third party moves (`source`) keeps more: its history is the data the task view totals, not a recent-steps strip.
TRAIL_SOURCED = _starpulse_events.TRAIL_SOURCED


def title_of(machine: str, task: str) -> str:
    """What names a machine's row: its task, or the machine for a session id, which never names one."""
    return machine if UUID.fullmatch(task) else task


def agent_of(machine: str, task: str, row: Any) -> dict[str, Any]:
    """The agent a machine's stored row places `task` as."""
    return placed_agent(
        machine, task, row.state, row.steps, from_json(row.trail), row.step_data, row.active_on.timestamp()
    )


def placed_agent(
    machine: str, task: str, state: str, steps: int, trail: list[Any], step_data: list[Any] | None, active: float
) -> dict[str, Any]:
    """`agent_of` a row read apart: a step with no `id` or data names neither."""
    for step, data in zip_longest(trail, step_data or []):
        if step["id"] is None:
            del step["id"]
        if data:
            step["data"] = data
    return _agent(machine, task, state, steps, trail, active)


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


class _Drawn:
    """A drawn machine as events are placed on it."""

    def __init__(self, machine: Mapping[str, Any]) -> None:
        self._machine = machine
        self.sourced = bool(machine.get("source"))
        self.links = [(link["state"], link["machine"]) for link in machine.get("submachines", ())]
        self.finals = [state["id"] for state in machine.get("states", ()) if state.get("final")]

    @cached_property
    def _table(self) -> Table:
        """Built at the first event: a Board is asked for its links alone."""
        return Table(dict(self._machine))

    def target(self, current: str | None, event: str) -> str | None:
        return self._table.target(current, event)


class Machines:
    """The machines `drawn`, as `_starpulse_events` asks for them: a task is a key by `keys`, any with none, and works in
    the Board lane `roles` names."""

    def __init__(
        self, drawn: Mapping[str, dict], keys: TaskKeys | None = None, roles: StateRoles | None = None
    ) -> None:
        self._machines = drawn
        self._keys = keys
        self._roles = roles
        self._held: dict[str, _Drawn] = {}

    def drawn(self, name: str) -> _Drawn | None:
        if (held := self._held.get(name)) is None and (machine := self._machines.get(name)) is not None:
            held = self._held[name] = _Drawn(machine)
        return held

    def working(self) -> str | None:
        return None if self._roles is None else self._roles.meant(Role.WORKING)

    def is_key(self, task: str) -> bool:
        return self._keys is None or self._keys.matches(task)


class Placer:
    """Places a machine event on the task it moved, given the task's agent as the machine last placed it (None if none).

    With `keys`, an event whose task is not a key of that scheme places nothing; a run is no task key, so `keys` leaves it be.
    `drawn` are the machines the page draws; an event for any other machine places nothing, as one of the Board does: its
    tasks come from their own writes.
    """

    def __init__(
        self, drawn: Mapping[str, dict], keys: TaskKeys | None = None, roles: StateRoles | None = None
    ) -> None:
        self.machines = Machines(drawn, keys, roles)

    def place(self, before: dict | None, event: MachineEvent) -> tuple[str, str, dict] | None:
        """The (machine, task, agent) the event leaves, or None when it places nothing, as a harness event exported after
        the session went quiet or ended does (`trails`)."""
        flow, run = event.machine, event.run
        task = event.task or run
        drawn = self.machines.drawn(flow)
        if task is None or drawn is None or flow == "board" or run is None and not self.machines.is_key(task):
            return None
        if flow == "harness" and before:
            quieted = max((step["at"] for step in before["trail"] if step["event"] in QUIETED), default=None)
            ended = max((step["at"] for step in before["trail"] if step["event"] == "SESSION_ENDED"), default=None)
            if trails(event.event, event.time, quieted, ended):
                return None
        row = None if before is None else {field: before[field] for field in ("state", "steps", "trail")}
        folded = _starpulse_events.fold(
            None if row is None else to_json(row).decode(),
            drawn,
            event.event_id,
            event.event,
            event.time,
            None if event.data is None else to_json(event.data).decode(),
        )
        if folded is None:
            return None
        row = from_json(folded)
        agent = _agent(flow, task, row["state"], row["steps"], row["trail"], event.time)
        return (
            flow,
            task,
            agent | ({"gone": True} if flow == "harness" and row["state"] == "ended" and not event.task else {}),
        )
