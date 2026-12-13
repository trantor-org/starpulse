"""The machine registry's tables. Only this package imports them (the `store-table-private` import contract)."""

from typing import get_args

from sqlalchemy import JSON, Column, Float, ForeignKey, MetaData, String, Table, UniqueConstraint

from starpulse.contracts.store_values import MachineStateRole, PolicyEnd
from starpulse.event_log.tables import one_of, stream_events, uuid_id  # noqa: F401  (revision 0074 imports it from here)

metadata = MetaData()

#: Every compiled definition ever activated, kept by the hash of the whole compiled definition so an Event is read
#: under the version that wrote it. Nothing prunes or rewrites it.
machine_versions = Table(
    "machine_versions",
    metadata,
    uuid_id(),
    Column("hash", String, nullable=False, unique=True),
    Column("machine", String, nullable=False),
    Column("document", JSON, nullable=False),
    Column("created_at", Float, nullable=False),
)

#: The version a machine's commands validate against: one row per machine.
machine_active = Table(
    "machine_active",
    metadata,
    uuid_id(),
    Column("machine", String, nullable=False, unique=True),
    Column("machine_version_id", String, ForeignKey("machine_versions.id"), nullable=False),
    Column("activated_at", Float, nullable=False),
)

#: Every machine ever activated, by the name it declares: its id outlives a retire.
machines = Table(
    "machines",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("name", String, nullable=False, unique=True),
)

#: One row per state of the version each machine last activated, written in the activating transaction.
machine_states = Table(
    "machine_states",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("machine_id", String(36), ForeignKey("machines.id"), nullable=False),
    Column("key", String, nullable=False),
    Column("role", String),
    one_of("machine_states", "role", get_args(MachineStateRole)),
    UniqueConstraint("machine_id", "key", name="uq_machine_states_key"),
)

#: Every policy ever written, by name: its id outlives an archive. `hash` is the version that governs, NULL while the
#: policy is archived.
policies = Table(
    "policies",
    metadata,
    uuid_id(),
    Column("name", String, nullable=False, unique=True),
    Column("hash", String),
)

#: One row per accepted write of a policy, kept: a version is read by its hash, which several writes may share.
policy_versions = Table(
    "policy_versions",
    metadata,
    uuid_id(),
    Column("policy_id", String(36), ForeignKey("policies.id"), nullable=False),
    Column("hash", String, nullable=False, index=True),
    Column("document", JSON, nullable=False),
    Column("created_at", Float, nullable=False),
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
    UniqueConstraint("policy_id", "binding", "end", name="uq_policy_states_end"),
)


#: The machine that moves Tasks, as the store keys it: the declared `name` of the Board's definition, never its file stem.
TASK_MACHINE = "Board"
