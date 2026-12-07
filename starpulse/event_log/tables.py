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


def seq_column(table: str) -> Column:
    """A table's position: unique, and each new row takes the next one, SQLite having one writer."""
    return Column(
        "seq",
        Integer,
        nullable=False,
        unique=True,
        default=literal_column(f"(SELECT coalesce(max(seq), 0) + 1 FROM {table})"),
    )


#: The append-only event log. `id` is the readers' cursor: SQLite's AUTOINCREMENT never hands a pruned id out again,
#: so a cursor only ever moves forward.
events = Table(
    "events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("stream", String, nullable=False),
    Column("event_id", String, nullable=False, unique=True),
    Column("fields", JSON, nullable=False),
    Column("at", Float, nullable=False),
    Index("ix_events_stream", "stream", "id"),
    Index("ix_events_at", "at"),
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

#: Dead: a singleton worker's lease, which nothing writes or reads now. A later release drops it.
leases = Table(
    "leases",
    metadata,
    uuid_id(),
    Column("name", String, nullable=False, unique=True),
    Column("holder", Integer, nullable=False),
    Column("taken_at", Float, nullable=False),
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
    Column("task_id", String, nullable=False),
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
)

#: The machines whose events keep no history: `latest_events` holds each one's newest event per task or run and
#: event name, and their moves are counted in the daily report and on `/metrics`. No machine-event row, Stay or
#: Trajectory point is stored for them.
LATEST_ONLY_MACHINES = frozenset({"harness", "pr-checks"})

#: The newest event of each (machine in `LATEST_ONLY_MACHINES`, task or run, event name), in `machine_events`' columns:
#: a newer event of the same name replaces its row, so a task holds at most one row per event name its machine has.
latest_events = Table(
    "latest_events",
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
    Column("state", String),
    Column("machine_version", String),
    Index("ix_latest_events_task_uuid", "task_uuid", "machine", "event"),
    Index("ix_latest_events_run", "run", "machine", "event"),
)

#: The daily report: one row per machine, local day (America/Phoenix, `YYYY-MM-DD`), state left and state entered, with
#: the moves counted and the seconds each had spent since the move before it. Written as a move is recorded and never
#: rebuilt; a first state on a machine has `from_state` '' and an unplaced one has `to_state` ''. Read by
#: `HistoryStore.daily_report`, which serves `GET /api/daily-reports`.
daily_report = Table(
    "daily_report",
    metadata,
    uuid_id(),
    Column("machine", String, nullable=False),
    Column("day", String, nullable=False),
    Column("from_state", String, nullable=False),
    Column("to_state", String, nullable=False),
    Column("count", Integer, nullable=False, server_default="0"),
    Column("seconds", Float, nullable=False, server_default="0"),
    Column("steps", Integer, nullable=False, server_default="0"),
    Column("wte", Float, nullable=False, server_default="0"),
    UniqueConstraint("machine", "day", "from_state", "to_state"),
)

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
#: written with its `link-written` event on the `task-link` stream of that UUID, in one transaction.
task_links = Table(
    "task_links",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("task_id", String, nullable=False),
    Column("role", String, nullable=False),
    Column("ref", String, nullable=False),
    Column("requested_by", String, nullable=False),
    Column("at", Float, nullable=False),
    Column("event_id", String, nullable=False),
    UniqueConstraint("task_id", "role", "ref"),
    Index("ix_task_links_ref", "ref", "role"),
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

#: One view's fold of one harness session, as plain JSON: the persisted result the analytics views combine, and no
#: signal behind it. A session has a `ledger` row (the state its next export folds from), the `calls`, `cost` and
#: `spend` results, and the skill-cost worker's `counted` and `counted_calls` rows. `folded_through` is the revision of the write that made
#: the row, taken from the `signal_folds_revision` setting. `basis` is dead, written as empty: the baseline squash drops
#: the column. `first_at` and `last_at` are the times of the session's first and last signal.
signal_folds = Table(
    "signal_folds",
    metadata,
    uuid_id(),
    Column("view", String, nullable=False),
    Column("harness", String, nullable=False),
    Column("session", String, nullable=False),
    Column("first_at", Float, nullable=False),
    Column("last_at", Float, nullable=False),
    Column("folded_through", Integer, nullable=False),
    Column("basis", String, nullable=False, default=""),
    Column("result", JSON, nullable=False),
    UniqueConstraint("view", "harness", "session"),
    Index("ix_signal_folds_last_at", "last_at"),
    Index("ix_signal_folds_basis", "basis"),
    Index("ix_signal_folds_through", "view", "folded_through"),  # a follower reads the folds past its cursor
    Index("ix_signal_folds_first_at", "first_at"),  # the oldest signal is one seek, not a scan of every fold
)

#: The parts of a session's fold that only grow, kept apart so a fold writes what it added rather than the whole list:
#: the `ledger` row's settled step rows and its `tail` of signals not yet settled, and the `spend` fold's settled steps.
#: A part is a JSON list written by the fold whose revision is its `part`; the list is its parts in `part` order, then
#: what the `signal_folds` row itself holds. Written by the session ledger, which owns the shape.
signal_fold_parts = Table(
    "signal_fold_parts",
    metadata,
    uuid_id(),
    Column("view", String, nullable=False),
    Column("harness", String, nullable=False),
    Column("session", String, nullable=False),
    Column("part", Integer, nullable=False),
    Column("result", JSON, nullable=False),
    UniqueConstraint("view", "harness", "session", "part"),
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
    Column("task_id", String, nullable=False),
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
    Column("task_id", String, nullable=False),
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
    Column("task", Integer, nullable=False),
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
    Column("task_uuid", String, nullable=False),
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
    Column("task_id", String, nullable=False),
    Column("at", Float, nullable=False),
    Column("model", String, nullable=False),
    Column("effort", String, nullable=False),
    Column("steps", Integer, nullable=False),
    Column("input", Integer, nullable=False),
    Column("output", Integer, nullable=False),
    Column("cache_read", Integer, nullable=False),
    Column("cache_write", Integer, nullable=False),
    Column("wte", Float, nullable=False),
    UniqueConstraint("task_id", "at", "model", "effort"),
)

#: The task the board dispatched each session to, by the session's own (transcript) id: its spend bills to it. One row
#: per session, the first dispatch's, written by `event_log.session_tasks` as the dispatch is published.
session_tasks = Table(
    "session_tasks",
    metadata,
    Column("harness", String, nullable=False),
    Column("session", String, nullable=False),
    Column("task", String, nullable=False),
    Column("at", Float),  # the dispatch event's time; NULL for a binding written before it was kept
    PrimaryKeyConstraint("harness", "session"),
)

#: Each session whose `spend` fold names a task (`spend.named`): one task's spend reads its own sessions' folds by it.
#: Derived from `signal_folds` by `views.adapters.outbound.task_spend`.
task_sessions = Table(
    "task_sessions",
    metadata,
    uuid_id(),
    Column("task", String, nullable=False),
    Column("harness", String, nullable=False),
    Column("session", String, nullable=False),
    UniqueConstraint("task", "harness", "session"),
    Index("ix_task_sessions_session", "harness", "session"),
)

#: Each task's spend in each phase over every session naming it (`spend.phase_rows`): the peers one task's norms are
#: drawn over, a phase whose last step is in the window standing in with its all-time `wte`, and in `row` the whole
#: phase row a task's own spend read answers from while its window cuts none of its sessions. Derived as `task_sessions`.
task_phase_spend = Table(
    "task_phase_spend",
    metadata,
    uuid_id(),
    Column("task", String, nullable=False),
    Column("phase", String, nullable=False),
    Column("profile", String, nullable=False),
    Column("wte", Float, nullable=False),
    Column("last_at", Float, nullable=False),
    Column("row", JSON, nullable=False),
    UniqueConstraint("task", "phase"),
    # Holds every column the read of a window's tasks and of its peers takes, so neither opens a row and its `row`
    Index("ix_task_phase_spend_peers", "task", "last_at", "phase", "profile", "wte"),
)

#: Every policy ever activated, kept by the hash of its document (the table rows `rows` gives). Nothing prunes or rewrites it.
policy_versions = Table(
    "policy_versions",
    metadata,
    uuid_id(),
    Column("hash", String, nullable=False, unique=True),
    Column("document", JSON, nullable=False),
    Column("created_at", Float, nullable=False),
)
#: The version that governs: one row, `slot` 1.
policy_active = Table(
    "policy_active",
    metadata,
    uuid_id(),
    Column("slot", Integer, nullable=False, unique=True),
    Column("policy_version_id", String, ForeignKey("policy_versions.id"), nullable=False),
    Column("activated_at", Float, nullable=False),
)

#: Each task's lane moves.
lane_changes = Table(
    "lane_changes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("event_id", String, nullable=False, unique=True),
    Column("old_status", String),
    Column("new_status", String, nullable=False),
    Column("observed_at", Float, nullable=False),
    Column("actor", String),
    Column("task_uuid", String, nullable=False),
    Column("machine_version", String),
    Index("ix_lane_changes_task_uuid", "task_uuid", "observed_at"),
    Index("ix_lane_changes_observed", "observed_at", "id"),
)
#: The steps each workflow was seen to run, with what each depended on.
learned_steps = Table(
    "learned_steps",
    metadata,
    uuid_id(),
    seq_column("learned_steps"),
    Column("workflow", String, nullable=False),
    Column("step", String, nullable=False),
    Column("depends", Text, nullable=False),
    Index("ux_learned_steps", "workflow", "step", unique=True),
)
