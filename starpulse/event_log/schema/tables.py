"""StarPulse's tables that more than one module reads or writes, in one metadata with the history's own.

The event log (`event_log`) and the history store (`history`) share a database, so
the tables they share are declared here, where neither module has to import the other.
"""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, get_args

import _starpulse_contracts
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    TypeDecorator,
    UniqueConstraint,
    cast,
    func,
    text,
)

from starpulse.contracts.documents.doc_types import DocType
from starpulse.contracts.sessions.account_pick import AccountRule, OutOfUsage
from starpulse.contracts.values.pull_values import TaskLinkRole
from starpulse.contracts.values.store_values import (
    ActionOutcome,
    CheckVerdict,
    Density,
    Effort,
    KeepMode,
    LinkRole,
    PullState,
    RunStatus,
    SessionState,
    StateChangeType,
    UsagePeriod,
)
from starpulse.event_log.schema.stamps import utc

metadata = MetaData()

#: The closed sets of the settings tables, as plain values so the tables import no model: `tests/unit/contracts/
#: test_settings_model.py` holds each equal to its model's `Literal` or enum.
_OPENS_ON = ("star-map", "kanban")
_CLOCK = ("24", "12")

#: How the database holds a time: UTC text, a fixed width, so the text sorts as the time does.
STORED_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


def stored(at: datetime | float) -> str:
    """`at`, a datetime or epoch seconds, as the text a `UtcDateTime` column holds, for a statement that binds it
    without the column's type."""
    return (_clamped(at) if isinstance(at, int | float) else at.astimezone(UTC)).strftime(STORED_FORMAT)


def from_stored(text: str | None) -> datetime | None:
    """The aware time a `UtcDateTime` column holds, for a read that bypasses the column's type."""
    return None if text is None else datetime.fromisoformat(text).replace(tzinfo=UTC)


def micros_sql(column: str) -> str:
    """SQL for the whole microseconds since the epoch of the stored time `column` names: times compare and add exactly."""
    # whole seconds only: an SQLite before 3.53 rounds a fraction of .9995 or more up to the next second
    return f"(unixepoch(substr({column}, 1, 19)) * 1000000 + CAST(substr({column}, 21) AS INTEGER))"


def epoch_sql(column: str) -> str:
    """SQL for the epoch seconds of the stored time `column` names, null for a null: whole microseconds over a million,
    which is what `datetime.timestamp` computes, so a read in SQL and one in Python give the same float."""
    return f"({micros_sql(column)} / 1000000.0)"


def iso_sql(column: str) -> str:
    """SQL for the stored time `column` names as a JSON string of its ISO 8601 text with its `Z` (`stamps.iso` writes the
    same text: no fraction when it is zero), a JSON null for a null."""
    clock = f"substr({column}, 1, 10) || 'T' || CASE WHEN substr({column}, 21) = '000000' THEN substr({column}, 12, 8) ELSE substr({column}, 12) END"
    return f"json(CASE WHEN {column} IS NULL THEN 'null' ELSE json_quote({clock} || 'Z') END)"


def iso_epoch_sql(seconds: str) -> str:
    """SQL for the epoch seconds `seconds` names as a JSON string of the ISO 8601 text `stamps.iso` writes: a time that
    a JSON document holds as a number, not a column's text. The fraction is rounded to the microsecond as Python does."""
    whole = f"(CAST({seconds} AS INTEGER) - ({seconds} < CAST({seconds} AS INTEGER)))"  # floored, so the fraction is never negative
    micros = f"CAST(round(({seconds} - {whole}) * 1000000) AS INTEGER)"
    clock = (
        f"strftime('%Y-%m-%dT%H:%M:%S', {whole} + ({micros} = 1000000), 'unixepoch')"
        f" || CASE WHEN {micros} IN (0, 1000000) THEN '' ELSE printf('.%06d', {micros}) END || 'Z'"
    )
    return f"json(CASE WHEN {seconds} IS NULL THEN 'null' ELSE json_quote({clock}) END)"


def epoch(column: Any) -> Any:
    """`epoch_sql` of a `UtcDateTime` column, as a statement part."""
    return (func.unixepoch(func.substr(column, 1, 19)) * 1000000 + cast(func.substr(column, 21), Integer)) / 1000000.0


#: The earliest and latest times the stored text spells with four digits of year, so it sorts as the time does.
_EARLIEST, _LATEST = datetime(1000, 1, 1, tzinfo=UTC), datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)


def _clamped(at: float) -> datetime:
    """`at` epoch seconds as a time, an infinity or a stand-in for one (a bound that nothing passes) at the nearest limit."""
    try:
        return min(max(utc(at), _EARLIEST), _LATEST)
    except OverflowError, OSError, ValueError:
        return _LATEST if at > 0 else _EARLIEST


class UtcDateTime(TypeDecorator[datetime]):
    """A point in time: an aware `datetime` in Python, UTC text with microseconds (`YYYY-MM-DD HH:MM:SS.ffffff`) in the
    database. A statement may bind epoch seconds, which a clock and a stream's entry give, and a read returns a datetime;
    a naive `datetime` is refused, since its zone is a guess."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | float | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, int | float):
            value = _clamped(value)
        if value.tzinfo is None:
            raise ValueError(f"a naive datetime has no zone: {value!r}")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


#: Where the database records the revision it is at.
VERSION_TABLE = "alembic_version"


def one_of(table: str, column: str, allowed: Iterable[str | int]) -> CheckConstraint:
    """The CHECK that holds a column to its model's closed set of values (`Literal`): `<column> IN (<values>)`."""
    values = (repr(value.value if isinstance(value, StrEnum) else value) for value in allowed)
    return CheckConstraint(f"{column} IN ({', '.join(values)})", name=f"ck_{table}_{column}")


def uuid_id() -> Column:
    """A table's primary key: the UUIDv7 a new row takes; a revision backfills a stored row's."""
    return Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7()))


def uuid_floor(at: float) -> str:
    """The least UUIDv7 of the millisecond of `at`, epoch seconds: every UUIDv7 minted since sorts at or after it. A
    stored id of another version carries no time, so it may sort either side."""
    return str(uuid.UUID(int=int(at * 1000) << 80))


def owners() -> tuple[Column, Column]:
    """A record's `created_by` and `updated_by` (`contracts.requests.writer`), each "" when no one is known."""
    return (
        Column("created_by", String, nullable=False, server_default=""),
        Column("updated_by", String, nullable=False, server_default=""),
    )


def task_key() -> ForeignKey:
    """The key a table that holds a task's id declares: its rows go with the task's row. It is checked at the commit, so
    a Task that takes its UUID late moves its rows to it before the row under it is written."""
    return ForeignKey("tasks.uuid", ondelete="CASCADE", deferrable=True, initially="DEFERRED")


#: Events not yet acked by JetStream: a row is written in the transaction of the state change that raised the event
#: and deleted once the stream acked its publish, so it holds only what is in flight. `seq` is the publish order: a new
#: row takes one past the newest the table holds, so the numbering restarts once the outbox empties.
event_outbox = Table(
    "event_outbox",
    metadata,
    uuid_id(),
    Column("seq", Integer, nullable=False, unique=True),
    Column("stream", String, nullable=False),
    Column("event_id", String, nullable=False, unique=True),
    Column("fields", JSON, nullable=False),
    Column("at", UtcDateTime, nullable=True),  # when the event was appended; a row an earlier release wrote has none
    Column("placed", Boolean, nullable=True),  # set by the machine placer in the transaction that placed the event
)

#: What an operator sets on the scheduler: one row, `scheduler_settings` in `starpulse.event_log.state.settings`. The migration
#: that made the table seeds the row, and a write names the columns it changes. `enabled_on` is when the
#: switch last changed; a null cap or limit leaves `starpulse.toml`'s in force.
scheduler_settings = Table(
    "scheduler_settings",
    metadata,
    uuid_id(),
    Column("slot", Integer, nullable=False, unique=True),
    Column("enabled", Boolean, nullable=False, server_default=text("0")),
    Column("enabled_on", UtcDateTime),
    Column("full_accounts", Boolean, nullable=False, server_default=text("0")),
    Column("account_rule", String, nullable=False, server_default=text(f"'{AccountRule.CLOSEST_REFRESH}'")),
    Column("account_high_water_percent", Integer, nullable=False, server_default=text("95")),
    Column("account_target", String, nullable=False, server_default=text("''")),
    Column("account_turn", String, nullable=False, server_default=text("''")),
    Column("account_out_of_usage", String, nullable=False, server_default=text(f"'{OutOfUsage.SWITCH}'")),
    Column("harness", String, nullable=False, server_default=text("'claude-code'")),
    Column("session_cap_claude_code", Integer),
    Column("session_cap_cursor", Integer),
    # its rule is the column's own: one added to the table's `caps` check would rebuild the table
    Column("session_cap_grok", Integer, CheckConstraint("session_cap_grok > 0", name="ck_scheduler_settings_cap_grok")),
    Column("quiet_start", String),
    Column("quiet_end", String),
    Column("quiet_timezone", String),
    Column("cpu_limit", Float),
    Column("memory_limit", Float),
    CheckConstraint("slot = 1", name="ck_scheduler_settings_one_row"),
    one_of("scheduler_settings", "account_rule", list(map(str, AccountRule))),
    one_of("scheduler_settings", "account_out_of_usage", list(map(str, OutOfUsage))),
    CheckConstraint(
        "account_high_water_percent >= 1 AND account_high_water_percent <= 100",
        name="ck_scheduler_settings_account_high_water",
    ),
    CheckConstraint("session_cap_claude_code > 0 AND session_cap_cursor > 0", name="ck_scheduler_settings_caps"),
    CheckConstraint(
        "cpu_limit > 0 AND cpu_limit <= 100 AND memory_limit > 0 AND memory_limit <= 100",
        name="ck_scheduler_settings_limits",
    ),
)

#: The status the scheduler last published: one row, which the scheduler worker replaces and the reads answer from.
scheduler_status = Table(
    "scheduler_status",
    metadata,
    uuid_id(),
    Column("slot", Integer, nullable=False, unique=True),
    Column("status", JSON, nullable=False),
    CheckConstraint("slot = 1", name="ck_scheduler_status_one_row"),
)

#: How every device draws the page: one row, `ui_preferences` in `starpulse.event_log.state.settings`.
ui_preferences = Table(
    "ui_preferences",
    metadata,
    uuid_id(),
    Column("slot", Integer, nullable=False, unique=True),
    Column("scale", Integer, nullable=False, server_default=text("100")),
    Column("motion", Boolean, nullable=False, server_default=text("1")),
    Column("opens_on", String, nullable=False, server_default=text("'star-map'")),
    Column("density", String, nullable=False, server_default=text(f"'{Density.COMFORTABLE}'")),
    Column("clock", String, nullable=False, server_default=text("'24'")),
    Column("theme_pack", String, nullable=False, server_default=text("'starpulse'")),
    Column("theme_background", String, nullable=False, server_default=text("'slate'")),
    Column("theme_imported", JSON, nullable=False, server_default=text("'[]'")),
    Column("starmap_keep", String, nullable=False, server_default=text(f"'{KeepMode.HOURS}'")),
    Column("starmap_hours", Float, nullable=False, server_default=text("24")),
    Column("kanban_keep", String, nullable=False, server_default=text(f"'{KeepMode.HOURS}'")),
    Column("kanban_hours", Float, nullable=False, server_default=text("24")),
    CheckConstraint("slot = 1", name="ck_ui_preferences_one_row"),
    CheckConstraint("scale >= 85 AND scale <= 150 AND scale % 5 = 0", name="ck_ui_preferences_scale"),
    one_of("ui_preferences", "opens_on", _OPENS_ON),
    one_of("ui_preferences", "density", list(map(str, Density))),
    one_of("ui_preferences", "clock", _CLOCK),
    one_of("ui_preferences", "starmap_keep", list(map(str, KeepMode))),
    one_of("ui_preferences", "kanban_keep", list(map(str, KeepMode))),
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
    uuid_id(),
    Column("harness", String, nullable=False, unique=True),
    Column("label", String, nullable=False),
    Column("sessions", Boolean, nullable=False),
    Column("reason", String),
    Column("tiers", JSON, nullable=False),
    Column("usage_period", String),
    Column("reset_day", Integer),
    one_of("harness_config", "usage_period", list(map(str, UsagePeriod))),
)

#: Each account settings have named and each harness the program runs, which gives it the `id` the API answers. Settings
#: and the program say what each is; the row only names it.
accounts = Table(
    "accounts",
    metadata,
    uuid_id(),
    Column("harness", String, nullable=False),
    Column("name", String, nullable=False),
    UniqueConstraint("harness", "name"),
)
harnesses = Table(
    "harnesses",
    metadata,
    uuid_id(),
    Column("name", String, nullable=False, unique=True),
)

#: The rules of the owner's validation profile as last applied, in one row, with the revision that rises when they
#: change, and the file last refused while it is. No row means no rule.
validation_profile = Table(
    "validation_profile",
    metadata,
    uuid_id(),
    Column("slot", Integer, nullable=False, unique=True),
    Column("revision", Integer, nullable=False),
    Column("rules", JSON, nullable=False),
    Column("refused_file", String),
    Column("refused_reason", String),
    CheckConstraint("slot = 1", name="ck_validation_profile_one_row"),
)

#: An adapter's settings, one row per adapter name: whether it runs and the settings its kind validates. A secret is
#: held by the name of its environment variable, never its value. A missing row means the adapter is off.
adapter_config = Table(
    "adapter_config",
    metadata,
    uuid_id(),
    Column("name", String, nullable=False, unique=True),
    Column("enabled", Boolean, nullable=False),
    Column("settings", JSON, nullable=False),
    Column("updated_on", UtcDateTime, nullable=False),
)

#: Each pull request the pull store holds, one row per (repository, number): `verdict` the record its readers judge
#: (`pulls.model.verdict`), `state` that record's state for the index, and `updated_on` the forge's ISO 8601 UTC time of
#: its latest change (equal-width, so it sorts as time).
pull_requests = Table(
    "pull_requests",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("repo", String, nullable=False),
    Column("number", Integer, nullable=False),
    Column("state", String, nullable=False),
    Column("updated_on", String, nullable=False),
    Column("verdict", JSON),
    one_of("pull_requests", "state", get_args(PullState)),
    UniqueConstraint("repo", "number"),
    Index("ix_pull_requests_state", "state", "repo"),
)

#: The GitHub adapter's working values for each pull request it wrote, beside its pull store row and pruned with it:
#: `fields` its per-check results, required set, head verdict, mergeability and read time, and `detail` its changed files and CI
#: trail. Only `github.adapters.outbound.pull.store` reads them.
github_pulls = Table(
    "github_pulls",
    metadata,
    uuid_id(),
    Column("pull_request_id", String, ForeignKey("pull_requests.id", ondelete="CASCADE"), nullable=False, unique=True),
    Column("fields", JSON, nullable=False),
    Column("detail", JSON),
)

#: Every run event and workflow event the ingest took, in the order it took them: the Run History `runs` and `workflows`
#: are folded from, and the only thing a refold reads. `payload` is the `runs:events` entry; `event_id` keeps a post sent
#: again from folding twice.
run_history = Table(
    "run_history",
    metadata,
    uuid_id(),
    Column(
        "seq",
        Integer,
        nullable=False,
        unique=True,
        default=text("(SELECT coalesce(max(seq), 0) + 1 FROM run_history)"),
    ),
    Column("event_id", String, nullable=False, unique=True),
    Column("event", String, nullable=False),
    Column("instance", String, nullable=False),
    Column("workflow", String, nullable=False),
    Column("run_id", String),
    Column("occurred_on", UtcDateTime, nullable=False),
    Column("payload", JSON, nullable=False),
)

#: The Run read model: one row per run, folded from `run_history` in the transaction that appends it (`runs/write_rules`).
#: A run's id is its key's UUID, so a refold rebuilds the same row.
runs = Table(
    "runs",
    metadata,
    uuid_id(),
    Column("instance", String, nullable=False),
    Column("workflow", String, nullable=False),
    Column("run_id", String, nullable=False),
    Column("status", String, nullable=False),
    Column("started_on", UtcDateTime),
    Column("finished_on", UtcDateTime),
    Column("task", String),
    Column("pr", Integer),
    Column("commit_sha", String),
    Column("attempt", Integer),
    Column("failure", String),
    Column("url", String),
    #: The engine's own status for the run when it differs from `status`, and the `KEY=value` parameters it started with.
    Column("raw", String),
    Column("params", JSON),
    #: Each step by name: `depends`, `status`, `raw` (the engine's own status for it), `started_at` and `finished_at`
    #: (ISO 8601 UTC, null until known).
    Column("steps", JSON, nullable=False),
    UniqueConstraint("instance", "workflow", "run_id"),
    one_of("runs", "status", map(str, RunStatus)),
    #: The jobs read seeks each workflow's newest and closed runs by this index, which holds what it tests, so it
    #: ranks no run of the table and reads no table row it leaves out.
    Index("ix_runs_history", "instance", "workflow", "started_on", "status", "finished_on"),
    #: Each workflow's failed runs, which the jobs read seeks without walking the runs that did not fail.
    Index(
        "ix_runs_failed",
        "instance",
        "workflow",
        "started_on",
        "finished_on",
        sqlite_where=text(f"status = '{RunStatus.FAILED}'"),
    ),
    #: Each workflow's unsettled runs; `runs.model.rows.UNSETTLED` spelled out, which the planner needs to match a read to it.
    Index(
        "ix_runs_unsettled",
        "instance",
        "workflow",
        sqlite_where=text(f"status IN ('{RunStatus.NOT_STARTED}', '{RunStatus.QUEUED}', '{RunStatus.RUNNING}')"),
    ),
)

#: The Run read model's workflows, one row each, folded from the same history as `runs`.
workflows = Table(
    "workflows",
    metadata,
    uuid_id(),
    Column("instance", String, nullable=False),
    Column("workflow", String, nullable=False),
    Column("schedule", JSON, nullable=False),
    Column("pool", String, nullable=False),
    Column("rerun", JSON),
    Column("start_url", String, nullable=False),
    UniqueConstraint("instance", "workflow"),
)

#: Every machine ever registered, by the one name it is spelled everywhere: lowercase, words joined by `-`, the stem of
#: its definition file. Its id outlives a retire. A row names no machine a document declares until one is activated.
#: `last_version_id` is the version a retired machine last ran, written by the retire.
machines = Table(
    "machines",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("name", String, nullable=False, unique=True),
    Column(
        "last_version_id",
        String(36),
        # `machine_versions` points back here, so this side is left out of the table order
        ForeignKey("machine_versions.id", use_alter=True, name="fk_machines_last_version_id"),
    ),
    #: Why the machine was archived; null for an active one and an archive that gave no reason.
    Column("archive_reason", Text),
    *owners(),
)

#: Every compiled definition ever activated, kept by the hash of the whole compiled definition so an Event is read
#: under the version that wrote it. Nothing prunes or rewrites it. `(machine_id, id)` is unique so a row that names a
#: version beside its machine can be held to the machine the version belongs to.
machine_versions = Table(
    "machine_versions",
    metadata,
    uuid_id(),
    Column("hash", String, nullable=False, unique=True),
    Column("machine_id", String(36), ForeignKey("machines.id"), nullable=False),
    Column("document", JSON, nullable=False),
    Column("created_on", UtcDateTime, nullable=False),
    UniqueConstraint("machine_id", "id", name="uq_machine_versions_machine_id_id"),
)

#: The version a machine's commands validate against: one row per machine.
machine_active = Table(
    "machine_active",
    metadata,
    uuid_id(),
    Column("machine_id", String(36), ForeignKey("machines.id"), nullable=False, unique=True),
    Column("machine_version_id", String, nullable=False),
    Column("activated_on", UtcDateTime, nullable=False),
    ForeignKeyConstraint(["machine_id", "machine_version_id"], ["machine_versions.machine_id", "machine_versions.id"]),
)

#: The Star Map geometry worked out from the active machines, one row per level of the map, so a start reads it and works
#: none out. `version` names the machines and the layout code it came from: a row of another version is worked out again.
machine_geometry = Table(
    "machine_geometry",
    metadata,
    uuid_id(),
    Column("level", String, nullable=False, unique=True),
    Column("version", String, nullable=False),
    Column("layout", JSON, nullable=False),
    Column("updated_on", UtcDateTime, nullable=False),
)

#: One row per state a machine has declared in a version it activated: a state a later version drops keeps its row, so
#: the history that names it still points at it. Written in the activating transaction. `(machine_id, id)` is unique so
#: a row that names a state beside its machine can be held to a state that machine declares.
machine_states = Table(
    "machine_states",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("machine_id", String(36), ForeignKey("machines.id"), nullable=False),
    Column("key", String, nullable=False),
    #: The words a person reads for the state, which the key is not: the label its version declares, else the key. A task
    #: shows it as its state; a state no version declares keeps the label it last had.
    Column("label", String, nullable=False),
    #: A key of `roles`, or `initial` or `final`, which the state's flags give it.
    Column("role", String),
    UniqueConstraint("machine_id", "key", name="uq_machine_states_key"),
    UniqueConstraint("machine_id", "id", name="uq_machine_states_machine_id_id"),
)

#: The states of the active Board version that end a task, those it names in `rests` first, then those it marks final,
#: each at its `position` there. `id` is the state's `machine_states.id`, held by no foreign key: a row is no reference
#: that pins a state's id. Each Board activation rewrites the rows in its transaction.
board_ends = Table(
    "board_ends",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("rests", Boolean, nullable=False),
    Column("position", Integer, nullable=False),
)

#: The state of the Board lane working tasks stand in, none while it has no such lane: worked out from the Board
#: document and the policies' role names, and rewritten by triggers on each write of either.
working_lane = Table(
    "working_lane",
    metadata,
    uuid_id(),
    Column("state_id", String(36), nullable=False, unique=True),
)

#: The owner's role list, applied whole: a key never changes and its label can. A dropped role keeps its row, `retired`,
#: for the history that names it; `position` orders the listed ones and `version` counts the applies.
roles = Table(
    "roles",
    metadata,
    uuid_id(),
    Column("key", String, nullable=False, unique=True),
    Column("label", String, nullable=False),
    Column("retired", Boolean, nullable=False, server_default=text("0")),
    Column("position", Integer, nullable=False),
    Column("version", Integer, nullable=False),
)


def machine_constraints() -> list:
    """The constraints of a table that names its machine by `machine_id`, its state by `state_id` and its version by
    `machine_version_id`: each is held to a row of that machine, and a state or version left null is no reference. The
    state is checked at the commit, so a machine that re-keys its states in one transaction may delete and rewrite
    their rows."""
    return [
        ForeignKeyConstraint(["machine_id"], ["machines.id"]),
        ForeignKeyConstraint(
            ["machine_id", "state_id"],
            ["machine_states.machine_id", "machine_states.id"],
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["machine_id", "machine_version_id"], ["machine_versions.machine_id", "machine_versions.id"]
        ),
    ]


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
    Column("machine_id", String(36), nullable=False),
    Column("event", String, nullable=False),
    Column("actor", String),
    Column("occurred_on", UtcDateTime, nullable=False),
    Column("sha", String),
    Column("task_id", String, task_key()),
    #: The state the event left the task in and the machine version active when it was recorded; null in a row recorded
    #: before they were kept, and `machine_version_id` null where the machine had no active version.
    Column("state_id", String(36)),
    Column("machine_version_id", String),
    *machine_constraints(),
    #: The history list finds and counts its entries from these five indexes, without reading the table.
    #: Counts every event of a machine (`machine.history`).
    Index("ix_machine_events_every", "machine_id"),
    Index("ix_machine_events_task_id", "task_id", "machine_id", "occurred_on", "seq"),
    Index("ix_machine_events_run", "run", "machine_id", "occurred_on", "seq"),
    Index("ix_machine_events_machine", "machine_id", "occurred_on", "seq", "task_id", "run"),
    Index("ix_machine_events_event", "machine_id", "event", "occurred_on", "seq", "task_id", "run"),
    Index("ix_machine_events_state", "machine_id", "state_id", "occurred_on", "seq", "task_id", "run"),
)

#: The state each entry revision d6f1b9c3a7e2 corrected held before, null for none, which its downgrade puts back. A row
#: outlives its entry, so no key ties it to one, and its key to the state keeps that state's row.
machine_event_old_states = Table(
    "machine_event_old_states",
    metadata,
    uuid_id(),
    Column("machine_event_id", String, nullable=False, unique=True),
    Column("state_id", String(36), ForeignKey("machine_states.id", deferrable=True, initially="DEFERRED")),
)

#: The machine whose events are a task's lane moves: `event` is `to_<lane>` and `state` the lane entered.
BOARD_MACHINE = "board"

#: The machines whose events keep no history: a harness session's or task's state stands on its `machine_tasks` row and a
#: pull request's checks on its `github_pulls` row, and their moves are counted on `/metrics`.
#: No machine-event row, Stay or Trajectory point is stored for them.
STATE_ONLY_MACHINES = frozenset(_starpulse_contracts.STATE_ONLY)

#: The run-keyed machines whose events are all kept: an unattended job's trail starts at its first step. Any other event
#: with no task keeps only its latest state.
RUN_TRAIL_MACHINES = frozenset(_starpulse_contracts.RUN_TRAIL)

#: Each milestone as the API last wrote it, keyed by its UUID `id`, minted at the create, with its `key` (`m-N`) unique
#: beside it. `at` is the last write's. Read by `stored_milestones`, the only milestone source.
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
    Column("at", UtcDateTime, nullable=False),
    #: Null for a row created, or archived, before the store kept the time, and `archived_on` for an open one.
    Column("created_on", UtcDateTime),
    Column("archived_on", UtcDateTime),
    Column("archive_reason", Text),
    #: When its last open task ended, null while one is open. Triggers on `tasks` keep it (revision f3a9c1d7e5b8), and it
    #: outlives the tasks the 30-day deletion removes.
    Column("closed_on", UtcDateTime),
    *owners(),
)


def _owner_list(name: str) -> Table:
    """One of the owner's lists, applied whole: a key never changes and its label can. A dropped item keeps its row,
    `retired`, for the history that names it; `version` is one more after each apply."""
    return Table(
        name,
        metadata,
        uuid_id(),
        Column("key", String, nullable=False, unique=True),
        Column("label", String, nullable=False),
        Column("retired", Boolean, nullable=False, server_default=text("0")),
        Column("position", Integer, nullable=False),
        Column("version", Integer, nullable=False),
    )


task_kinds = _owner_list("task_kinds")
task_types = _owner_list("task_types")
#: The phases each kind's tasks take, in order.
task_kind_paths = Table(
    "task_kind_paths",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("kind_id", String, ForeignKey("task_kinds.id", ondelete="CASCADE"), nullable=False),
    Column("position", Integer, nullable=False),
    Column("phase", String, nullable=False),
    UniqueConstraint("kind_id", "position"),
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
    Column("at", UtcDateTime, nullable=False),
    Column("pull_request_id", String, ForeignKey("pull_requests.id", ondelete="SET NULL"), nullable=True),
    one_of("task_links", "role", get_args(LinkRole)),
    UniqueConstraint("task_id", "role", "ref"),
    Index("ix_task_links_ref", "ref", "role"),
    Index("ix_task_links_pull_request", "pull_request_id"),
    Index("ux_task_links_delivers", "ref", unique=True, sqlite_where=text(f"role = '{TaskLinkRole.DELIVERS}'")),
)

#: What each run of a policy command that names a `result` printed for a pull request of its task, written as `ERROR`
#: before it runs. The newest of a name for a pull request counts, while `head_sha` is that request's head. A task's rows
#: go with it; `pull_request_id` is no key, since a pull request may be pruned first.
check_results = Table(
    "check_results",
    metadata,
    uuid_id(),
    Column("task_id", String, task_key(), nullable=False),
    Column("pull_request_id", String),
    Column("name", String, nullable=False),
    Column("verdict", String, nullable=False),
    Column("head_sha", String),
    Column("details", String),
    Column("recorded_on", UtcDateTime, nullable=False),
    one_of("check_results", "verdict", map(str, CheckVerdict)),
    Index("ix_check_results_task", "task_id", "id"),
)

#: One row per action the task actor ran, `WAITING` until it ends, and per failure of its own, which names no policy.
#: `key` names the moment, policy and binding, so a moment handed again takes no action twice; `depth` is how many policy
#: actions led to the moment its failure raises. A task's rows go with it; an action on no task, such as a milestone's,
#: names none.
actor_history = Table(
    "actor_history",
    metadata,
    uuid_id(),
    Column("key", String, nullable=False, unique=True),
    Column("task_id", String, task_key(), nullable=True),
    Column("policy", String),
    Column("policy_version", Integer),
    Column("rule", String),
    Column("kind", String, nullable=False),
    Column("outcome", String, nullable=False),
    Column("reason", String),
    Column("depth", Integer, nullable=False),
    Column("started_on", UtcDateTime, nullable=False),
    Column("ended_on", UtcDateTime),
    one_of("actor_history", "outcome", map(str, ActionOutcome)),
    Index("ix_actor_history_task", "task_id"),
    Index("ix_actor_history_waiting", "task_id", sqlite_where=text(f"outcome = '{ActionOutcome.WAITING}'")),
)

#: Why a run adapter instance cannot be read: its own report (`read`) or its stopped worker (`stopped`), deleted when
#: that ends.
run_errors = Table(
    "run_errors",
    metadata,
    uuid_id(),
    Column("instance", String, nullable=False),
    Column("kind", String, nullable=False),
    Column("error", String, nullable=False),
    one_of("run_errors", "kind", ("read", "stopped")),
    UniqueConstraint("instance", "kind"),
)

#: A task's workspace, one row for the folder its sessions work in: kept when one session replaces another, and stamped
#: `removed_on` rather than deleted when it is removed, until a new one replaces it. `earlier` lists the folders made
#: before `folder`, on the machine of another session, which the removal takes too. `made_by` lists the account of each
#: machine a `make` command ran on or a `harness` workspace's session started on, `[harness, name]` or null for
#: StarPulse's own; a `commands` removal visits those machines too.
workspaces = Table(
    "workspaces",
    metadata,
    uuid_id(),
    Column("task_id", String, task_key(), nullable=False),
    Column("kind", String, nullable=False),
    Column("folder", String, nullable=False),
    Column("made_on", UtcDateTime, nullable=False),
    Column("ready_on", UtcDateTime),
    Column("removed_on", UtcDateTime),
    Column("earlier", JSON),
    Column("made_by", JSON),
    one_of("workspaces", "kind", ("harness", "commands")),
    UniqueConstraint("task_id"),
)

#: The board's documents: one row per doc file, owned by exactly one task (`task_id`, its UUID) or one milestone
#: (`milestone_id`) from its create on, and deleted with its owner; the application then deletes the file. A `reference`
#: cites exactly one target, a file path, a URL or a document's UUID, which no other type holds. `path` is relative to the board's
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
    Column("target_path", String, nullable=True),
    Column("target_url", String, nullable=True),
    #: No foreign key: a reference outlives the document it cites, and deleting it deletes no target.
    Column("target_document_id", String, nullable=True),
    #: The retry key the doc's create was sent under, which knows that create again; null for none.
    Column("request_key", String, nullable=True),
    #: When the doc's row moved to the archive; null for an open doc and one archived before the store kept the time.
    Column("archived_on", UtcDateTime),
    Column("archive_reason", Text),
    *owners(),
    one_of("documents", "type", get_args(DocType)),
    CheckConstraint("(task_id IS NULL) != (milestone_id IS NULL)", name="ck_documents_owner"),
    CheckConstraint(
        "(target_path IS NOT NULL) + (target_url IS NOT NULL) + (target_document_id IS NOT NULL) = (type = 'reference')"
        " AND trim(coalesce(target_path, target_url, target_document_id)) IS NOT ''",
        name="ck_documents_target",
    ),
    Index("ix_documents_key", "key"),
    Index("ix_documents_number", text('CAST(substr("key", 5) AS INTEGER)')),  # a create seeks the highest number
    Index("ix_documents_task", "task_id"),
    Index("ix_documents_milestone", "milestone_id"),
)

#: What the Model requests of a task spent while it was at one of its Trajectory points, per model and effort ('' when the
#: harness recorded none): `machine_event_id` is the newest state-bearing `machine_events` row of the task, on any machine,
#: at or before the request's own time, so each request is held once, and the row goes with its event. A Stay's spend is
#: the rows of the events inside it. `background` counts the `steps` that were background calls: a side request with no subagent.
#: The `opening_*` columns are the part of the row that was a session's opening step, its first main-thread request, and
#: the `building_*` ones the part taken building (the main session's steps outside a review round and a non-reviewing
#: subagent's), no opening step among them.
#: Added to as requests arrive and never rebuilt.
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
    Column("background", Integer, nullable=False, server_default="0"),
    Column("opening_steps", Integer, nullable=False, server_default="0"),
    Column("opening_input", Integer, nullable=False, server_default="0"),
    Column("opening_output", Integer, nullable=False, server_default="0"),
    Column("opening_cache_read", Integer, nullable=False, server_default="0"),
    Column("opening_cache_write", Integer, nullable=False, server_default="0"),
    Column("opening_wte", Float, nullable=False, server_default="0"),
    Column("building_steps", Integer, nullable=False, server_default="0"),
    Column("building_input", Integer, nullable=False, server_default="0"),
    Column("building_output", Integer, nullable=False, server_default="0"),
    Column("building_cache_read", Integer, nullable=False, server_default="0"),
    Column("building_cache_write", Integer, nullable=False, server_default="0"),
    Column("building_wte", Float, nullable=False, server_default="0"),
    one_of("task_spend", "effort", get_args(Effort)),
    UniqueConstraint("machine_event_id", "model", "effort"),
)

#: The id of each spend write the writer made in the last day: one sent again after the writer went before answering is
#: found here and adds nothing a second time. The write that adds a row also deletes those a day old.
spend_writes = Table(
    "spend_writes",
    metadata,
    Column("id", String, primary_key=True),
    Column("at", UtcDateTime, nullable=False),
    Index("ix_spend_writes_at", "at"),
)

#: The task (its UUID, `task_id`) the board dispatched each session to, by the session's own (transcript) id, a UUID, with
#: the name of its harness, one that has an adapter: its spend bills to it. One row per session, written by
#: `event_log.sessions.tasks` as the dispatch is published and kept at the first dispatch's `task_id` and `at`. `dispatch_name`, `replaces`, `rebind` and `dispatched_on` are the
#: newest dispatch's: the session name it carried, the holder it replaced, whether it resumed a parked session, and
#: when; null for a session no dispatch bound. `model` and `effort` are the pair the session runs on now, in its harness's
#: terms: the launch's, then each change its harness reports; null until either is known. `reason` is why the session
#: started: `claim` for a dispatch nothing woke, else what woke the task; null for a session the board drove no start of.
#: A session link's recency in SQL, over the table or alias `{0}`: its newest dispatch, else when it was bound.
SESSION_LINKED = """coalesce({0}."dispatched_on", {0}."at", '')"""

session_tasks = Table(
    "session_tasks",
    metadata,
    uuid_id(),
    Column("harness", String, nullable=False),
    Column("session", String, nullable=False),
    Column("task_id", String, task_key(), nullable=False),
    Column("at", UtcDateTime),  # when bound, a dispatch's event time; NULL for a binding written before it was kept
    Column("dispatch_name", String),
    Column("replaces", String),
    Column("rebind", Boolean),
    Column("dispatched_on", UtcDateTime),
    Column("model", String),
    Column("effort", String),
    Column("reason", String),
    Column("state", String, nullable=False, server_default=str(SessionState.ENDED)),
    Column("settled_on", UtcDateTime),
    Column("nudged_on", UtcDateTime),
    Column("ended_on", UtcDateTime),  # NULL too for a row ended by the backfill with no recorded end
    Column("account", String),
    Column("terminal", String),  # the terminal adapter and its handle; NULL in a harness's own app
    Column("harness_ids", JSON),  # the harness's own ids of this session, oldest first; `session` is the issued one
    # the task's recorded holder: a claim marks it, its release clears it. A dispatch's row is live before its claim
    Column("claimed_on", UtcDateTime),
    Column("profile_seq", Integer),  # rises with each change of the row's pair, which wakes the session stream
    one_of("session_tasks", "state", list(map(str, SessionState))),
    UniqueConstraint("harness", "session"),
    Index("ix_session_tasks_task_id", "task_id", "dispatched_on"),
    Index("uq_session_tasks_live_task", "task_id", unique=True, sqlite_where=text(f"state <> '{SessionState.ENDED}'")),
    Index("uq_session_tasks_claimed_task", "task_id", unique=True, sqlite_where=text("claimed_on IS NOT NULL")),
    Index("ix_session_tasks_harness_ids", "harness", sqlite_where=text("harness_ids IS NOT NULL")),
    Index("ix_session_tasks_profile_seq", "profile_seq"),
)

#: Each change of a session's model or effort, appended and never rewritten: the pair before and after, when and why. A
#: start that reopens a session's own row with its reason is one too, whose pair may not differ.
session_profile_history = Table(
    "session_profile_history",
    metadata,
    uuid_id(),
    Column("session_id", String, ForeignKey("session_tasks.id", ondelete="CASCADE"), nullable=False),
    Column("previous_model", String),
    Column("previous_effort", String),
    Column("model", String),
    Column("effort", String),
    Column("at", UtcDateTime, nullable=False),
    Column("reason", String, nullable=False),
    Index("ix_session_profile_history_session_id", "session_id", "at"),
)


def _state(column: str) -> Column:
    return Column(column, String(36), ForeignKey("machine_states.id", deferrable=True, initially="DEFERRED"))


#: Each change of a task's state, appended in the transaction that writes the task and never rewritten: a trigger refuses
#: an update, and a delete while the task's row stands.
task_state_changes = Table(
    "task_state_changes",
    metadata,
    uuid_id(),
    Column("task_id", String, task_key(), nullable=False),
    Column("type", String, nullable=False),
    #: The state the task held before the write, null for the write that filed it.
    _state("from_state_id"),
    #: The state the write entered, null when it moved none.
    _state("to_state_id"),
    #: The `session_tasks` row of the writing session. It has no foreign key: that row goes with its own task's.
    Column("session_id", String),
    Column("actor", String, nullable=False),
    #: Why: a freeze's reason, an ask's paragraph or an answer's words; null for every other type.
    Column("reason", Text),
    Column("created_on", UtcDateTime, nullable=False),
    one_of("task_state_changes", "type", StateChangeType),
    Index("ix_task_state_changes_task_id", "task_id", "created_on", "id"),
    #: A machine write asks whether any row still names a state before it deletes it.
    Index("ix_task_state_changes_from_state_id", "from_state_id"),
    Index("ix_task_state_changes_to_state_id", "to_state_id"),
)

#: Each finished task's spend per phase as its cell's norm counts it: the cell and the moment it finished then, the
#: phase's main profile, its weighted tokens and its steps, and the task's building profile (`built`, '' for none). Replaced whole when the task finishes again or spends more,
#: and gone with the task's row.
spend_weights = Table(
    "spend_weights",
    metadata,
    uuid_id(),
    Column("task_id", String, task_key(), nullable=False),
    Column("phase", String, nullable=False),
    Column("kind", String, nullable=False),
    Column("size", Integer, nullable=False),
    Column("finished_on", UtcDateTime, nullable=False),
    Column("profile", String, nullable=False),
    Column("wte", Float, nullable=False),
    Column("steps", Integer, nullable=False),
    Column("built", String, nullable=False, server_default=""),
    UniqueConstraint("task_id", "phase", name="uq_spend_weights_task_phase"),
    Index("ix_spend_weights_cell", "kind", "size", "finished_on"),
)

#: The medians of each (kind, size) cell (`spend.norms`), by phase and profile ('' for every profile mixed), over the
#: tasks of `spend_weights` that finished in the 7 days before its newest, `finished_on`.
spend_norms = Table(
    "spend_norms",
    metadata,
    uuid_id(),
    Column("kind", String, nullable=False),
    Column("size", Integer, nullable=False),
    Column("phase", String, nullable=False),
    Column("profile", String, nullable=False),
    Column("finished_on", UtcDateTime, nullable=False),
    Column("median", Float, nullable=False),
    UniqueConstraint("kind", "size", "phase", "profile", name="uq_spend_norms_cell_phase_profile"),
)

#: What each finished task spent beside its norm, a row a task, which `SpendNorm` keeps: the list of what tasks spent
#: reads nothing else of it. `kind` and `size` are its cell's ('' and 0 for none), `profile` its main one, `norm` and the
#: medians of its cell's other tasks as last weighed. A trigger drops the row of a task whose cell or finish an edit moves.
spend_records = Table(
    "spend_records",
    metadata,
    uuid_id(),
    Column("task_id", String, task_key(), nullable=False),
    Column("finished_on", UtcDateTime, nullable=False),
    Column("kind", String, nullable=False),
    Column("size", Integer, nullable=False),
    Column("profile", String, nullable=False),
    Column("steps", Integer, nullable=False),
    Column("wte", Float, nullable=False),
    Column("norm", Float),
    Column("steps_median", Float),
    Column("wte_per_step_median", Float),
    UniqueConstraint("task_id", name="uq_spend_records_task"),
    Index("ix_spend_records_finished", "finished_on", "task_id", "kind", "size", "wte", "norm"),
    Index("ix_spend_records_cell", "kind", "size"),
)

#: Each recorded task's tokens, models and compactions by phase, as JSON, which the list's `FULL` view reads. A table
#: of its own, so a norm that moves rewrites no phases.
spend_record_phases = Table(
    "spend_record_phases",
    metadata,
    uuid_id(),
    Column("task_id", String, task_key(), nullable=False),
    Column("phases", String, nullable=False),
    UniqueConstraint("task_id", name="uq_spend_record_phases_task"),
)

#: The median steps and `wte` per step of each cell's tasks, by main profile ('' for every one), which a task with no
#: record is weighed against.
spend_step_medians = Table(
    "spend_step_medians",
    metadata,
    uuid_id(),
    Column("kind", String, nullable=False),
    Column("size", Integer, nullable=False),
    Column("profile", String, nullable=False),
    Column("steps", Float),
    Column("wte_per_step", Float),
    UniqueConstraint("kind", "size", "profile", name="uq_spend_step_medians_cell_profile"),
)
