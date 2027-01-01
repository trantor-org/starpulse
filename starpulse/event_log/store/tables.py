"""The machine registry's tables. Only this package imports them (the `store-table-private` import contract)."""

from typing import get_args

from sqlalchemy import JSON, Column, ForeignKey, MetaData, String, Table, Text, UniqueConstraint

from starpulse.contracts.values.store_values import PolicyEnd
from starpulse.event_log.schema.tables import (
    UtcDateTime,
    board_ends,
    machine_active,
    machine_states,
    machine_versions,
    machines,
    one_of,
    owners,
    uuid_id,
)

__all__ = [
    "TASK_MACHINE",
    "board_ends",
    "machine_active",
    "machine_states",
    "machine_versions",
    "machines",
    "metadata",
    "policies",
    "policy_states",
    "policy_versions",
]

metadata = MetaData()

#: Every policy ever written, by name: its id outlives an archive. `hash` is the version that governs, NULL while the
#: policy is archived.
policies = Table(
    "policies",
    metadata,
    uuid_id(),
    Column("name", String, nullable=False, unique=True),
    Column("hash", String),
    Column("archive_reason", Text),
    *owners(),
)

#: One row per accepted write of a policy, kept: a version is read by its hash, which several writes may share.
policy_versions = Table(
    "policy_versions",
    metadata,
    uuid_id(),
    Column("policy_id", String(36), ForeignKey("policies.id"), nullable=False),
    Column("hash", String, nullable=False, index=True),
    Column("document", JSON, nullable=False),
    Column("created_on", UtcDateTime, nullable=False),
)

#: The state each end of a governing policy's Transition hooks named, by id. A machine write replaces its state rows
#: under the same ids, so `machine_state_id` declares no constraint.
policy_states = Table(
    "policy_states",
    metadata,
    uuid_id(),
    Column("policy_id", String(36), ForeignKey("policies.id"), nullable=False),
    Column("binding", String, nullable=False),
    Column("end", String, nullable=False),
    Column("machine_state_id", String(36), nullable=False),
    one_of("policy_states", "end", get_args(PolicyEnd)),
    UniqueConstraint("policy_id", "binding", "end", "machine_state_id", name="uq_policy_states_end"),
)


#: The machine that moves Tasks, as the store keys it.
TASK_MACHINE = "board"
