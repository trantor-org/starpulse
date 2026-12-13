"""StarPulse's tables that more than one module reads or writes, in one metadata with the history's own.

The event log (`event_log`) and the history store (`history`) share a database, so
the tables they share are declared here, where neither module has to import the other.
"""

import uuid
from collections.abc import Iterable
from typing import get_args

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)

from starpulse.contracts.doc_types import DocType
from starpulse.contracts.store_values import Checks, Effort, Harness, LinkRole, Mergeable, PullState

metadata = MetaData()

#: The closed sets of the settings tables, as plain values so the tables import no model: `tests/unit/contracts/
#: test_settings_model.py` holds each equal to its model's `Literal` or enum.
_HARNESSES = ("claude-code", "cursor")
_OPENS_ON = ("constellation", "kanban")
_DENSITY = ("comfortable", "compact")
_CLOCK = ("24", "12")
_KEEP = ("midnight", "hours", "off")

#: Where the database records the revision it is at.
VERSION_TABLE = "alembic_version"


def one_of(table: str, column: str, allowed: Iterable[str | int]) -> CheckConstraint:
    """The CHECK that holds a column to its model's closed set of values (`Literal`): `<column> IN (<values>)`."""
    return CheckConstraint(f"{column} IN ({', '.join(map(repr, allowed))})", name=f"ck_{table}_{column}")


def uuid_id() -> Column:
    """A table's primary key: the UUIDv7 a new row takes; a revision backfills a stored row's."""
    return Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7()))


def task_key() -> ForeignKey:
    """The key a table that holds a task's id declares: its rows go with the task's row. It is checked at the commit, so
    a Task that takes its UUID late moves its rows to it before the row under it is written."""
    return ForeignKey("tasks.uuid", ondelete="CASCADE", deferrable=True, initially="DEFERRED")


#: Events not yet acked by JetStream: a row is written in the transaction of the state change that raised the event
#: and deleted once the stream acked its publish, so it holds only what is in flight. `seq` is the publish order and the
#: cursor: `insert_event` takes the next one past every cursor it handed out, deleted rows included.
event_outbox = Table(
    "event_outbox",
    metadata,
    uuid_id(),
    Column("seq", Integer, nullable=False, unique=True),
    Column("stream", String, nullable=False),
    Column("event_id", String, nullable=False, unique=True),
    Column("fields", JSON, nullable=False),
    Column("at", Float, nullable=True),  # when the event was appended; a row an earlier release wrote has none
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

#: What an operator sets on the scheduler: one row, `scheduler_settings` in `starpulse.contracts.settings`. The migration
#: that made the table seeds the row, and a write names the columns it changes. `enabled_at` is the epoch second the
#: switch last changed; a null cap or limit leaves `starpulse.toml`'s in force.
scheduler_settings = Table(
    "scheduler_settings",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("enabled", Boolean, nullable=False, server_default=text("0")),
    Column("enabled_at", Float),
    Column("full_accounts", Boolean, nullable=False, server_default=text("0")),
    Column("harness", String, nullable=False, server_default=text("'claude-code'")),
    Column("session_cap_claude_code", Integer),
    Column("session_cap_cursor", Integer),
    Column("quiet_start", String),
    Column("quiet_end", String),
    Column("quiet_timezone", String),
    Column("cpu_limit", Float),
    Column("memory_limit", Float),
    CheckConstraint("id = 1", name="ck_scheduler_settings_one_row"),
    one_of("scheduler_settings", "harness", _HARNESSES),
    CheckConstraint("session_cap_claude_code > 0 AND session_cap_cursor > 0", name="ck_scheduler_settings_caps"),
    CheckConstraint(
        "cpu_limit > 0 AND cpu_limit <= 100 AND memory_limit > 0 AND memory_limit <= 100",
        name="ck_scheduler_settings_limits",
    ),
)

#: How every device draws the page: one row, `ui_preferences` in `starpulse.contracts.settings`.
ui_preferences = Table(
    "ui_preferences",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("scale", Integer, nullable=False, server_default=text("100")),
    Column("motion", Boolean, nullable=False, server_default=text("1")),
    Column("opens_on", String, nullable=False, server_default=text("'constellation'")),
    Column("density", String, nullable=False, server_default=text("'comfortable'")),
    Column("clock", String, nullable=False, server_default=text("'24'")),
    Column("theme_pack", String, nullable=False, server_default=text("'starpulse'")),
    Column("theme_background", String, nullable=False, server_default=text("'slate'")),
    Column("theme_imported", JSON, nullable=False, server_default=text("'[]'")),
    Column("starmap_keep", String, nullable=False, server_default=text("'hours'")),
    Column("starmap_hours", Float, nullable=False, server_default=text("24")),
    Column("kanban_keep", String, nullable=False, server_default=text("'hours'")),
    Column("kanban_hours", Float, nullable=False, server_default=text("24")),
    CheckConstraint("id = 1", name="ck_ui_preferences_one_row"),
    CheckConstraint("scale >= 85 AND scale <= 150 AND scale % 5 = 0", name="ck_ui_preferences_scale"),
    one_of("ui_preferences", "opens_on", _OPENS_ON),
    one_of("ui_preferences", "density", _DENSITY),
    one_of("ui_preferences", "clock", _CLOCK),
    one_of("ui_preferences", "starmap_keep", _KEEP),
    one_of("ui_preferences", "kanban_keep", _KEEP),
    CheckConstraint(
        "starmap_hours >= 1 AND starmap_hours <= 720 AND kanban_hours >= 1 AND kanban_hours <= 720",
        name="ck_ui_preferences_hours",
    ),
)

#: The harness config an operator kept over the declared one, one row per harness: whether a session can start on it and
#: what each tier runs there. No row means the declared config holds.
harness_config = Table(
    "harness_config",
    metadata,
    Column("harness", String, primary_key=True),
    Column("label", String, nullable=False),
    Column("sessions", Boolean, nullable=False),
    Column("reason", String),
    Column("tiers", JSON, nullable=False),
    one_of("harness_config", "harness", _HARNESSES),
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
    one_of("pull_requests", "state", get_args(PullState)),
    one_of("pull_requests", "mergeable", get_args(Mergeable)),
    one_of("pull_requests", "checks", get_args(Checks)),
    UniqueConstraint("repo", "number"),
    Index("ix_pull_requests_state", "state", "repo"),
)

#: Each machine's events, a task's history until its task is deleted. `seq` is the order they were recorded in, which a
#: reader orders by, never by the UUID `id`: a row takes the next one past the newest.
machine_events = Table(
    "machine_events",
    metadata,
    uuid_id(),
    Column(
        "seq",
        Integer,
        nullable=False,
        unique=True,
        default=text("(SELECT coalesce(max(seq), 0) + 1 FROM machine_events)"),
    ),
    Column("event_id", String, nullable=False, unique=True),
    Column("run", String),
    Column("machine", String, nullable=False),
    Column("event", String, nullable=False),
    Column("actor", String),
    Column("occurred_at", Float, nullable=False),
    Column("sha", String),
    Column("task_id", String),
    #: The state the event left the task in and the hash of the machine version active when it was recorded; null in a
    #: row recorded before they were kept, and `machine_version` null where the machine had no active version.
    Column("state", String),
    Column("machine_version", String),
    Index("ix_machine_events_task_id", "task_id", "machine", "occurred_at"),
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
    Column("adrs", JSON, nullable=False),
    Column("archived", Boolean, nullable=False, server_default=text("0")),
    #: How many writes the row has had: a write moves it from the version it read, so one that lost the race is refused.
    Column("version", Integer, nullable=False, server_default="0"),
    Column("at", Float, nullable=False),
    #: Frozen: an opaque id of the last write, kept for the release before it, which a later release drops.
    Column("event_id", String, nullable=False),
)

#: Dead: nothing writes or reads it. Its rows were the Events of each Task, which the Task's row now holds; a later
#: release drops it.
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

#: Each pull request a task delivers or cites, keyed by the task's UUID so a renamed task keeps its links. A row is
#: written in one transaction, and a link already stored or already removed is refused by the row itself. `pull_request_id` is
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
    one_of("task_links", "role", get_args(LinkRole)),
    UniqueConstraint("task_id", "role", "ref"),
    Index("ix_task_links_ref", "ref", "role"),
    Index("ix_task_links_pull_request", "pull_request_id"),
    Index("ux_task_links_delivers", "ref", unique=True, sqlite_where=text("role = 'delivers'")),
)

#: The board's documents: one row per doc file, owned by exactly one task (`task_id`, its UUID) or one milestone
#: (`milestone_id`), and deleted with its owner; the application then deletes the file. `path` is relative to the board's
#: root (`docs/specs/doc-1 - x.md`, or `archive/docs/...` once archived), found by `key` (`doc-N`), which an archived doc
#: may share. The file holds the content, of any type; a Markdown file keeps its title and type in its front matter too.
#: `names` holds a Markdown doc's UUID and former ids, space-separated, so neither is looked for in the files; NULL until
#: a start reads them. Event-log pruning deletes a Done task's rows with it, and its files.
documents = Table(
    "documents",
    metadata,
    uuid_id(),
    Column("key", String, nullable=False),
    Column("path", String, nullable=False, unique=True),
    Column("title", String, nullable=False),
    Column("type", String, nullable=False),
    Column("names", String, nullable=True),
    Column("task_id", String, task_key(), nullable=True),
    Column("milestone_id", String, ForeignKey("milestones.id", ondelete="CASCADE"), nullable=True),
    one_of("documents", "type", get_args(DocType)),
    CheckConstraint("(task_id IS NULL) != (milestone_id IS NULL)", name="ck_documents_owner"),
    Index("ix_documents_key", "key"),
    Index("ix_documents_task", "task_id"),
    Index("ix_documents_milestone", "milestone_id"),
)

#: What the Model requests of a task spent while it was at one of its Trajectory points, per model and effort ('' when the
#: harness recorded none): `machine_event_id` is the newest state-bearing `machine_events` row of the task, on any machine,
#: at or before the request's own time, so each request is held once, and the row goes with its event. A Stay's spend is
#: the rows of the events inside it. Added to as requests arrive and never rebuilt.
task_spend = Table(
    "task_spend",
    metadata,
    uuid_id(),
    Column("machine_event_id", String, ForeignKey("machine_events.id", ondelete="CASCADE"), nullable=False),
    Column("model", String, nullable=False),
    Column("effort", String, nullable=False),
    Column("steps", Integer, nullable=False),
    Column("input", Integer, nullable=False),
    Column("output", Integer, nullable=False),
    Column("cache_read", Integer, nullable=False),
    Column("cache_write", Integer, nullable=False),
    Column("wte", Float, nullable=False),
    Column("compactions", Integer, nullable=False, server_default="0"),
    one_of("task_spend", "effort", get_args(Effort)),
    UniqueConstraint("machine_event_id", "model", "effort"),
)

#: The task (its UUID, `task_id`) the board dispatched each session to, by the session's own (transcript) id, a UUID, with
#: the harness' enum name: its spend bills to it. One row per session, written by `event_log.session_tasks` as the
#: dispatch is published and kept at the first dispatch's `task_id` and `at`. `dispatch_name`, `replaces`, `rebind` and `dispatched_at` are the
#: newest dispatch's: the session name it carried, the holder it replaced, whether it resumed a parked session, and
#: when; null for a session no dispatch bound.
session_tasks = Table(
    "session_tasks",
    metadata,
    uuid_id(),
    Column("harness", String, nullable=False),
    Column("session", String, nullable=False),
    Column("task_id", String, nullable=False),
    Column("at", Float),  # the dispatch event's time; NULL for a binding written before it was kept
    Column(
        "profile", String
    ),  # the profile the session's start carried; NULL when it carried none or was bound before it was kept
    Column("dispatch_name", String),
    Column("replaces", String),
    Column("rebind", Boolean),
    Column("dispatched_at", Float),
    one_of("session_tasks", "harness", [harness.value for harness in Harness]),
    UniqueConstraint("harness", "session"),
    Index("ix_session_tasks_task_id", "task_id", "dispatched_at"),
)
