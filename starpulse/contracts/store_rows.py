"""The one model of each machine, policy and event outbox row: every column a store table holds, typed once.

A table's columns, their nullability and each closed set of values are checked against its model by
`tests/unit/contracts/test_store_row_models.py`, and a closed set (`MachineStateRole`, `PolicyEnd`) is the `<column> IN
(<values>)` CHECK its table declares, built from the model's own values.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue

__all__ = [
    "EventOutboxRow",
    "MachineActiveRow",
    "MachineEventRow",
    "MachineRow",
    "MachineStateRole",
    "MachineStateRow",
    "MachineTaskRow",
    "MachineVersionRow",
    "PolicyEnd",
    "PolicyRow",
    "PolicyStateRow",
    "PolicyVersionRow",
]

#: The engine's five roles, and the `initial` and `final` a machine's state declares by its flags.
MachineStateRole = Literal["initial", "final", "ready", "working", "review", "attention", "done"]
#: The end of a binding's Transition hook a policy state names.
PolicyEnd = Literal["from", "to"]


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MachineVersionRow(_Row):
    id: str
    hash: str
    machine: str
    document: dict[str, JsonValue]
    created_at: float


class MachineActiveRow(_Row):
    id: str
    machine: str
    machine_version_id: str
    activated_at: float


class MachineRow(_Row):
    id: str
    name: str


class MachineStateRow(_Row):
    id: str
    machine_id: str
    key: str
    role: MachineStateRole | None


class MachineEventRow(_Row):
    id: str
    seq: int
    event_id: str
    run: str | None
    machine: str
    event: str
    actor: str | None
    occurred_at: float
    sha: str | None
    task_id: str | None
    state: str | None
    machine_version: str | None


class MachineTaskRow(_Row):
    id: str
    machine: str
    state: str
    steps: int
    trail: str
    step_data: list[JsonValue] | None
    active_at: float
    seq: int
    task_id: str


class PolicyRow(_Row):
    id: str
    name: str
    hash: str | None


class PolicyVersionRow(_Row):
    id: str
    policy_id: str
    hash: str
    document: dict[str, JsonValue]
    created_at: float


class PolicyStateRow(_Row):
    id: str
    policy_id: str
    binding: str
    end: PolicyEnd
    machine_state_id: str


class EventOutboxRow(_Row):
    id: str
    seq: int
    stream: str
    event_id: str
    fields: dict[str, JsonValue]
    at: float | None
