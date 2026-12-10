"""StarPulse's tables that more than one module reads or writes, in one metadata with the history's own.

The event log (`event_log`) and the history store (`history`) share a database, so
the tables they share are declared here, where neither module has to import the other.
"""

import uuid

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    literal_column,
    text,
)

metadata = MetaData()

#: Where the database records the revision it is at.
VERSION_TABLE = "alembic_version"


def uuid_id() -> Column:
    """A table's primary key: the UUIDv7 a new row takes; a revision backfills a stored row's."""
    return Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7()))


def task_key() -> ForeignKey:
    """The key a table that holds a task's id declares: its rows go with the task's row. It is checked at the commit, so
    a Task that takes its UUID late moves its rows to it before the row under it is written."""
    return ForeignKey("tasks.uuid", ondelete="CASCADE", deferrable=True, initially="DEFERRED")


def seq_column(table: str) -> Column:
    """A table's position: unique, and each new row takes the next one, SQLite having one writer."""
    return Column(
        "seq",
        Integer,
        nullable=False,
        unique=True,
        default=literal_column(f"(SELECT coalesce(max(seq), 0) + 1 FROM {table})"),
    )


#: Events not yet acked by JetStream: a row is written in the transaction of the state change that raised the event
#: and deleted once the stream acked its publish, so it holds only what is in flight.
event_outbox = Table(
    "event_outbox",
    metadata,
    Column(
        "id", Integer, primary_key=True, autoincrement=True
    ),  # the readers' cursor: SQLite's AUTOINCREMENT never hands an acked row's id out again, so it only moves forward
    Column("stream", String, nullable=False),
    Column("event_id", String, nullable=False, unique=True),
    Column("fields", JSON, nullable=False),
    Column("at", Float, nullable=True),  # when the event was appended; a row an earlier release wrote has none
    sqlite_autoincrement=True,
)

#: How far each reader of the log got: an integer position and, for a reader that rebuilds state, the snapshot it
#: rebuilds from. A snapshot the model cannot validate is not read; the reader replays from the log.
checkpoints = Table(
    "checkpoints",
    metadata,
    Column("name", String, primary_key=True),
    Column("position", Integer, nullable=False),
    Column("state", JSON(none_as_null=True), nullable=True),
    Column("saved_at", Float, nullable=False),
)

#: An operator setting the instance keeps across restarts: the scheduler switch and the Admin
#: display, theme and Board choices. One row per key, with the epoch second it was last written; a missing row means the
#: setting's default.
settings = Table(
    "settings",
    metadata,
    uuid_id(),
    Column("key", String, nullable=False, unique=True),
    Column("value", JSON, nullable=False),
    Column("updated_at", Float, nullable=False),
)

#: An adapter's settings, one row per adapter name: whether it runs and the settings its kind validates. A secret is
#: held by the name of its environment variable, never its value. A missing row means the adapter is off.
adapter_config = Table(
    "adapter_config",
    metadata,
    Column("name", String, primary_key=True),
    Column("enabled", Boolean, nullable=False),
    Column("settings", JSON, nullable=False),
    Column("updated_at", Float, nullable=False),
)

#: What a worker keeps for others to read: its projection, status, beat and metrics, one row per name. `version` rises
#: with each write, so a reader that remembers the version it applied knows when to read again. Operator settings stay
#: in `settings`.
worker_state = Table(
    "worker_state",
    metadata,
    uuid_id(),
    Column("name", String, nullable=False, unique=True),
    Column("state", JSON, nullable=False),
    Column("version", Integer, nullable=False),
    Column("updated_at", Float, nullable=False),
)

#: The scheduler's run ledger: one row per finished run, the labelled data admission learns demand from. `peak` is the
#: demand the run drew per capacity dimension; `recorded_at` is the epoch second the run was recorded (a run imported
#: from the old JSONL file carries that file's modification time). Event-log pruning never touches it.
scheduler_runs = Table(
    "scheduler_runs",
    metadata,
    uuid_id(),
    seq_column("scheduler_runs"),
    Column("tier", String, nullable=False),
    Column("points", Integer, nullable=False),
    Column("outcome", String, nullable=False),
    Column("duration_s", Float, nullable=False),
    Column("peak", JSON, nullable=False),
    Column("recorded_at", Float, nullable=False),
    Column("task_id", String, task_key(), nullable=False),
    Index("ix_scheduler_runs_tier_points", "tier", "points"),
    Index("ix_scheduler_runs_task_id", "task_id"),
)

#: The native board's retired tasks: a finished task's file taken off the board, so its reads and numbering scan fewer
#: files, kept whole by its front matter `id` (`task`) under its file `name`, to be restored as that file. `retired_at`
#: is the epoch second it was retired or imported and `milestone_id` the `id` of the front matter's milestone, null for a task
#: with none. Event-log pruning never touches it.
retired_tasks = Table(
    "retired_tasks",
    metadata,
    #: Stored as `id` and `key`; a result row is keyed by the stored name, so a read of the task key by name labels it.
    Column("id", String, key="uuid", primary_key=True),
    Column("key", String, key="task", nullable=False),
    Column("name", String, nullable=False),
    Column("text", Text, nullable=False),
    Column("retired_at", Float, nullable=False),
    Column("milestone_id", String),
    Index("ux_retired_tasks_task", "task", unique=True),
    Index("ix_retired_tasks_retired_at", "retired_at"),  # the change poll's count and max read this alone
    Index("ix_retired_tasks_milestone", "milestone_id", "task"),  # a milestone's tasks, by id
)

#: Each pull request the PR store read from GitHub, one row per (repository, number), replaced by each read of an open
#: one and never read again once `state` is MERGED or CLOSED (a MERGED row without `merge_sha` is read until it has one). `checks` is the required-check rollup (pass, failing,
#: pending, none), `required` each required check as {name, result}, `updated_at` GitHub's own ISO 8601 UTC text
#: (equal-width, so it sorts as time), `fetched_at` the epoch second this row was read and `detail` what the Board's
#: per-task pull request state reads beside the served fields (merge commit and time, commits behind main, changed
#: files and the CI history), null in a row saved before it was kept.
pull_requests = Table(
    "pull_requests",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("repo", String, nullable=False),
    Column("number", Integer, nullable=False),
    Column("state", String, nullable=False),
    Column("is_draft", Boolean, nullable=False),
    Column("mergeable", String, nullable=False),
    Column("base", String, nullable=False),
    Column("head", String, nullable=False),
    Column("body", Text, nullable=False),
    Column("checks", String, nullable=False),
    Column("required", JSON, nullable=False),
    Column("threads", Integer, nullable=False),
    Column("updated_at", String, nullable=False),
    Column("merged_at", String),
    Column("merge_sha", String),
    Column("fetched_at", Float, nullable=False),
    Column("detail", JSON, nullable=True),
    Column("head_ref", String),
    Column("unresolved", JSON),
    Column("title", String),
    Column("rollup", JSON),
    UniqueConstraint("repo", "number"),
    Index("ix_pull_requests_state", "state", "repo"),
)

machine_events = Table(
    "machine_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("event_id", String, nullable=False, unique=True),
    Column("run", String),
    Column("machine", String, nullable=False),
    Column("event", String, nullable=False),
    Column("actor", String),
    Column("occurred_at", Float, nullable=False),
    Column("sha", String),
    Column("task_uuid", String),
    #: The state the event left the task in and the hash of the machine version active when it was recorded; null in a
    #: row recorded before they were kept, and `machine_version` null where the machine had no active version.
    Column("state", String),
    Column("machine_version", String),
    Index("ix_machine_events_task_uuid", "task_uuid", "machine", "occurred_at"),
    Index("ix_machine_events_run", "run", "machine", "occurred_at"),
    Index("ix_machine_events_machine", "machine", "occurred_at"),
)

#: The machine whose events are a task's lane moves: `event` is `to_<lane>` and `state` the lane entered.
BOARD_MACHINE = "board"

#: The machines whose events keep no history: a harness session's or task's state stands on its `machine_tasks` row and a
#: pull request's checks on its `pull_requests` row, and their moves are counted on `/metrics`.
#: No machine-event row, Stay or Trajectory point is stored for them.
STATE_ONLY_MACHINES = frozenset({"harness", "pr-checks"})

#: Each milestone as the API last wrote it, keyed by its UUID `id`, minted at the create, with its `key` (`m-N`) unique
#: beside it: a row is written in the transaction that appends its `milestone-*` event to the `milestone` stream of that
#: key, so the row is the stream's fold. `at` and `event_id` are the last write's. Read by `stored_milestones`, the only
#: milestone source.
milestones = Table(
    "milestones",
    metadata,
    Column("id", String, primary_key=True),
    Column("key", String, nullable=False, unique=True),
    Column("title", String, nullable=False),
    Column("outcome", Text, nullable=False, server_default=""),
    Column("description", Text, nullable=False, server_default=""),
    Column("retro", Text, nullable=False, server_default=""),
    Column("specs", JSON, nullable=False),
    Column("adrs", JSON, nullable=False),
    Column("archived", Boolean, nullable=False, server_default=text("0")),
    Column("at", Float, nullable=False),
    Column("event_id", String, nullable=False),
)

#: Each pull request a task delivers or cites, keyed by the task's UUID so a renamed task keeps its links. A row is
#: written with its `link-written` event on the `task-link` stream of that UUID, in one transaction. `pull_request_id` is
#: the `pull_requests` row `ref` names, null until the pull store saves it and once the prune deletes it; `ref` stays.
task_links = Table(
    "task_links",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("task_id", String, task_key(), nullable=False),
    Column("role", String, nullable=False),
    Column("ref", String, nullable=False),
    Column("requested_by", String, nullable=False),
    Column("at", Float, nullable=False),
    Column("event_id", String, nullable=False),
    Column("pull_request_id", String, ForeignKey("pull_requests.id", ondelete="SET NULL"), nullable=True),
    UniqueConstraint("task_id", "role", "ref"),
    Index("ix_task_links_ref", "ref", "role"),
    Index("ix_task_links_pull_request", "pull_request_id"),
    Index("ux_task_links_delivers", "ref", unique=True, sqlite_where=text("role = 'delivers'")),
)

#: The native board's doc index: one row per doc file, `path` relative to the board's root (`docs/specs/doc-1 - x.md`, or
#: `archive/docs/...` once archived), found by `key` (`doc-N`), which an archived doc may share. `id` is the doc's front
#: matter UUID, else one minted when it is indexed. The file holds the content, of any type; a Markdown file keeps its title
#: and type in its front matter too. `names` holds a Markdown doc's UUID and former ids, space-separated, so neither is
#: looked for in the files; NULL until a start reads them. Event-log pruning never touches it.
doc_index = Table(
    "doc_index",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("path", String, nullable=False, unique=True),
    Column("key", String, nullable=False),
    Column("title", String, nullable=False),
    Column("type", String, nullable=False),
    Column("names", String, nullable=True),
    Index("ix_doc_index_key", "key"),
)

#: One case's Trace: the skill one session executed on one task, its main-thread Activities in order (adjacent repeats
#: collapsed) and their `cluster_key`, so two cases of the same distinctive work share a key. Written by the session
#: ledger when the case ends, or `unfinished` when its session ended first; the trace clusters read it (`traces`), and
#: the task detail reads one task's by its `task_id`.
traces = Table(
    "traces",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("harness", String, nullable=False),
    Column("session", String, nullable=False),
    Column("task_id", String, task_key(), nullable=False),
    Column("skill", String, nullable=False),
    Column("started_at", Float, nullable=False),
    Column("ended_at", Float, nullable=False),
    Column("activities", JSON, nullable=False),
    Column("cluster_key", String, nullable=False),
    Column("unfinished", Boolean, nullable=False),
    UniqueConstraint("harness", "session", "task_id", "skill", "started_at"),
    Index("ix_traces_cluster_key", "cluster_key"),
    Index("ix_traces_task_id", "task_id", "started_at"),
)

#: Each Stay of a task: a state it held on a machine from `entered_at` for `seconds` (null while it holds it). `spend`
#: is, per model and effort, the Model step count, the four token classes and the WTE the Stay held before spend moved to
#: `point_spend` (`[]` for none; null when unknown, for a state entered before this table); nothing adds to it.
#: The history write opens and closes it (`flow_metrics.adapters.outbound.stays`).
stays = Table(
    "stays",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("task_id", String, task_key(), nullable=False),
    Column("machine", String, nullable=False),
    Column("state", String, nullable=False),
    Column("entered_at", Float, nullable=False),
    Column("seconds", Float),
    Column("reconstructed", Boolean, nullable=False, server_default="0"),
    Column("spend", JSON(none_as_null=True)),
    UniqueConstraint("task_id", "machine", "entered_at"),
)

#: Each task's Trajectory points, one per tasked machine-event row, kept for good so that row can leave. Repeated text
#: is a code in `trajectory_codes` and the task one in `trajectory_tasks`; `seq` orders a task's points of one time.
#: The key is the per-task read, so there is no other index.
trajectory_points = Table(
    "trajectory_points",
    metadata,
    Column(
        "task",
        Integer,
        ForeignKey("trajectory_tasks.code", ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        nullable=False,
    ),
    Column("at", Float, nullable=False),
    Column("seq", Integer, nullable=False),
    Column("machine", Integer, nullable=False),
    Column("event", Integer, nullable=False),
    Column("state", Integer),
    Column("version", Integer),
    PrimaryKeyConstraint("task", "at", "seq"),
    sqlite_with_rowid=False,
)

#: The code each task's Trajectory points name it by.
trajectory_tasks = Table(
    "trajectory_tasks",
    metadata,
    Column("code", Integer, primary_key=True),
    Column("task_uuid", String, task_key(), nullable=False),
    Index("ix_trajectory_tasks_task_uuid", "task_uuid"),
)

#: The code of each machine, event, state and machine version a Trajectory point names.
trajectory_codes = Table(
    "trajectory_codes",
    metadata,
    Column("code", Integer, primary_key=True),
    Column("text", String, nullable=False, unique=True),
)

#: What the Model requests of a task spent while it was at one Trajectory point, per model and effort ('' when the
#: harness recorded none): `at` is the entry of the newest Stay of the task, on any machine, at or before the request's
#: own time, so each request is held once. A Stay's spend is the points inside it. Added to as requests arrive and never
#: rebuilt.
point_spend = Table(
    "point_spend",
    metadata,
    uuid_id(),
    Column("task_id", String, task_key(), nullable=False),
    Column("at", Float, nullable=False),
    Column("model", String, nullable=False),
    Column("effort", String, nullable=False),
    Column("steps", Integer, nullable=False),
    Column("input", Integer, nullable=False),
    Column("output", Integer, nullable=False),
    Column("cache_read", Integer, nullable=False),
    Column("cache_write", Integer, nullable=False),
    Column("wte", Float, nullable=False),
    Column("compactions", Integer, nullable=False, server_default="0"),
    UniqueConstraint("task_id", "at", "model", "effort"),
)

#: The task the board dispatched each session to, by the session's own (transcript) id, a UUID, with the harness' enum
#: name: its spend bills to it. One row per session, written by `event_log.session_tasks` as the dispatch is published
#: and kept at the first dispatch's `task` and `at`. `dispatch_name`, `replaces`, `rebind` and `dispatched_at` are the
#: newest dispatch's: the session name it carried, the holder it replaced, whether it resumed a parked session, and
#: when; null for a session no dispatch bound.
session_tasks = Table(
    "session_tasks",
    metadata,
    Column("harness", String, nullable=False),
    Column("session", String, nullable=False),
    Column("task", String, nullable=False),
    Column("at", Float),  # the dispatch event's time; NULL for a binding written before it was kept
    Column(
        "profile", String
    ),  # the profile the session's start carried; NULL when it carried none or was bound before it was kept
    Column("dispatch_name", String),
    Column("replaces", String),
    Column("rebind", Boolean),
    Column("dispatched_at", Float),
    PrimaryKeyConstraint("harness", "session"),
    Index("ix_session_tasks_task", "task", "dispatched_at"),
)

#: Dead: nothing writes or reads it. Its rows were copied into `machine_events` as the `board` machine's events by revision
#: a8d4c2e6f0b1, which is where a task's lane moves live now; a later release drops it.
lane_changes = Table(
    "lane_changes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("event_id", String, nullable=False, unique=True),
    Column("old_status", String),
    Column("new_status", String, nullable=False),
    Column("state_id", String(36), nullable=True),
    Column("observed_at", Float, nullable=False),
    Column("actor", String),
    Column("task_uuid", String, task_key(), nullable=False),
    Column("machine_version", String),
    Index("ix_lane_changes_task_uuid", "task_uuid", "observed_at"),
    Index("ix_lane_changes_observed", "observed_at", "id"),
)
