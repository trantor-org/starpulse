"""The one model of each machine, policy and event outbox row: every column a store table holds, typed once.

A table's columns, their nullability and each closed set of values are checked against its model by
`tests/unit/event_log/test_store_row_models.py`, and a closed set (`PolicyEnd`) is the `<column> IN (<values>)` CHECK
its table declares, built from the model's own values.
"""

from pydantic import AwareDatetime, BaseModel, ConfigDict, JsonValue

from starpulse.contracts.values.store_values import PolicyEnd

__all__ = [
    "EventOutboxRow",
    "MachineActiveRow",
    "MachineEventRow",
    "MachineRow",
    "MachineStateRow",
    "MachineTaskRow",
    "MachineVersionRow",
    "PolicyEnd",
    "PolicyRow",
    "PolicyStateRow",
    "PolicyVersionRow",
    "RoleRow",
]


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MachineVersionRow(_Row):
    id: str
    hash: str
    machine_id: str
    document: dict[str, JsonValue]
    created_on: AwareDatetime


class MachineActiveRow(_Row):
    id: str
    machine_id: str
    machine_version_id: str
    activated_on: AwareDatetime


class MachineRow(_Row):
    id: str
    name: str
    last_version_id: str | None
    archive_reason: str | None
    created_by: str
    updated_by: str


class MachineStateRow(_Row):
    id: str
    machine_id: str
    key: str
    label: str
    role: str | None


class RoleRow(_Row):
    id: str
    key: str
    label: str
    retired: bool
    position: int
    version: int


class MachineEventRow(_Row):
    id: str
    seq: int
    event_id: str
    run: str | None
    machine_id: str
    event: str
    actor: str | None
    occurred_on: AwareDatetime
    sha: str | None
    task_id: str | None
    state_id: str | None
    machine_version_id: str | None


class MachineTaskRow(_Row):
    id: str
    machine_id: str
    state_id: str
    machine_version_id: str | None
    steps: int
    trail: str
    step_data: list[JsonValue] | None
    active_on: AwareDatetime
    subject_kind: str
    task_id: str | None
    run: str | None
    left_on: AwareDatetime | None
    entered_on: AwareDatetime | None
    parent_state_id: str | None


class PolicyRow(_Row):
    id: str
    name: str
    hash: str | None
    archive_reason: str | None
    created_by: str
    updated_by: str


class PolicyVersionRow(_Row):
    id: str
    policy_id: str
    hash: str
    document: dict[str, JsonValue]
    created_on: AwareDatetime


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
    at: AwareDatetime | None
    placed: bool | None
