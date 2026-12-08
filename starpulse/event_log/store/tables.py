"""The event store's tables. Only this package imports them (the `store-table-private` import contract), so every
write to a stream goes through `EventStore`."""

from sqlalchemy import JSON, Column, Float, ForeignKey, Index, Integer, MetaData, String, Table, UniqueConstraint, text

from starpulse.event_log.tables import uuid_id

metadata = MetaData()

#: One row per Event, in the order appended. Nothing prunes it; only revision 0085 rewrote `subject_id`, to the UUID.
stream_events = Table(
    "stream_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("event_id", String, nullable=False, unique=True),
    Column("subject_kind", String, nullable=False),
    Column("subject_id", String, nullable=False),
    Column("version", Integer, nullable=False),
    Column("type", String, nullable=False),
    Column("schema_version", Integer, nullable=False),
    Column("at", Float, nullable=False),
    Column("actor", String, nullable=False),
    Column("writer", String, nullable=False),
    Column("definition_hash", String),
    Column("causation_id", String),
    Column("correlation_id", String),
    Column("payload", JSON, nullable=False),
    UniqueConstraint("subject_kind", "subject_id", "version", name="uq_starpulse_stream_events_version"),
    #: Finds the stream a key names: a task stream is keyed by its UUID and its `TaskKeyed` Event carries the key.
    Index("ix_stream_events_task_key", text("json_extract(payload, '$.key')"), sqlite_where=text("type = 'TaskKeyed'")),
    sqlite_autoincrement=True,
)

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
policy_writes = Table(
    "policy_writes",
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
    UniqueConstraint("policy_id", "binding", "end", name="uq_policy_states_end"),
)

#: One row per action a binding ran, kept: the policy and version that governed, the task and the raised hook point.
#: `source` names the raise, so a replayed one runs nothing twice.
action_runs = Table(
    "action_runs",
    metadata,
    uuid_id(),
    Column("source", String, nullable=False),
    Column("policy", String, nullable=False),
    Column("policy_version", String, nullable=False),
    Column("binding", String, nullable=False),
    Column("task", String, nullable=False),
    Column("hook", JSON, nullable=False),
    Column("kind", String, nullable=False),
    Column("result", String, nullable=False),
    Column("reason", String),
    Column("at", Float, nullable=False),
    UniqueConstraint("source", "policy", "binding", name="uq_action_runs_raise"),
    Index("ix_action_runs_task", "task", "at"),
)

#: The newest Task Event id, as a statement for `EventLog.run_on_wake`'s `signal`.
NEWEST_EVENT = f"SELECT max(id) FROM {stream_events.name}"


#: The machine that moves Tasks, as the store keys it: the declared `name` of the Board's definition, never its file stem.
TASK_MACHINE = "Board"
