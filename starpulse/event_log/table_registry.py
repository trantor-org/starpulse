"""Every StarPulse table's class, and the tables each derived family folds from.

A durable table holds rows no event rebuilds, the task rows among them: only a migration changes them; a derived
one is dropped, created and refolded when its family's stamp changes; an
ephemeral one is rewritten by its owner while it runs; a dead one nothing writes or reads, left declared until the
baseline squash drops it. The search, facets and vectors tables are created outside this chain and left out.
"""

import hashlib
import time
from collections.abc import Iterable, Sequence
from typing import NamedTuple

from sqlalchemy import Connection, Engine, Table, delete, insert, select
from sqlalchemy.schema import CreateIndex, CreateTable

from starpulse.event_log.tables import settings

KINDS = ("durable", "derived", "ephemeral", "dead")


class Family(NamedTuple):
    """The derived tables one stamp covers, and the tables their fold reads."""

    tables: tuple[str, ...]
    reads: tuple[str, ...]


def _t(*names: str) -> tuple[str, ...]:
    return tuple(f"starpulse_{name}" for name in names)


FAMILIES: dict[str, Family] = {
    "snapshots": Family(_t("snapshot_deltas"), _t("tasks")),
    "task_spend": Family(_t("task_sessions", "task_phase_spend"), _t("signal_folds", "signal_fold_parts")),
}
_DURABLE = _t(
    "events",
    "machine_events",
    "latest_events",
    "tasks",
    "task_criteria",
    "task_comments",
    "board_keys",
    "machine_tasks",
    "lane_changes",
    "signal_folds",
    "signal_fold_parts",
    "stream_events",
    "checkpoints",
    "settings",
    "learned_steps",
    "scheduler_runs",
    "retired_tasks",
    "pull_requests",
    "machine_versions",
    "machine_active",
    "policy_versions",
    "policy_active",
    "session_tasks",
    "task_links",
    "daily_report",
    "doc_index",
    "traces",
    "stays",
    "milestones",
    "point_spend",
) + (  # unprefixed: the inbox's names are the readers' own, and new tables take no prefix
    "github_inbox",
    "github_inbox_state",
    "github_reconcile_state",
    "trajectory_points",
    "trajectory_tasks",
    "trajectory_codes",
    "machines",
    "machine_states",
)
CLASSES: dict[str, str] = {
    **dict.fromkeys(_DURABLE, "durable"),
    **dict.fromkeys((t for family in FAMILIES.values() for t in family.tables), "derived"),
    **dict.fromkeys(_t("worker_state"), "ephemeral"),
    **dict.fromkeys(_t("leases"), "dead"),
}

#: The `starpulse_signal_folds` views declared unread: a migration may delete their rows, and no other view's, once the
#: release before it reads none of them.
UNREAD_VIEWS = frozenset({"counted_steps", "steps"})


#: The feature that reads each kept table, so a table nothing needs is not kept. One read only by a script outside this
#: package names the script.
READERS: dict[str, str] = {
    "starpulse_events": "Task History and the log's followers",
    "starpulse_machine_events": "machine state, conformance and session delivery",
    "starpulse_latest_events": "the Board's newest holder and machine facts",
    "starpulse_lane_changes": "lane history, conformance replay and the board import",
    "starpulse_learned_steps": "run graphs drawn from the steps seen",
    "starpulse_stream_events": "the event store's optimistic-concurrency writes and projections",
    "starpulse_checkpoints": "each log reader's resume position",
    "starpulse_settings": "operator settings and reader cursors",
    "starpulse_worker_state": "worker status and the series `/metrics` relays",
    "starpulse_scheduler_runs": "scheduler admission and its run metrics",
    "starpulse_retired_tasks": "task reads of a retired task",
    "starpulse_pull_requests": "the task's pull request state",
    "starpulse_machine_versions": "the machine registry",
    "starpulse_machine_active": "the machine registry",
    "machines": "the machine registry",
    "machine_states": "the machine record's state ids",
    "starpulse_policy_versions": "the policy store",
    "starpulse_policy_active": "the policy store",
    "starpulse_session_tasks": "billing a session's spend to its dispatched task",
    "starpulse_task_links": "a task's pull request links",
    "starpulse_daily_report": "the daily report",
    "starpulse_doc_index": "the board's doc reads",
    "starpulse_traces": "the task trace",
    "starpulse_stays": "time and spend per state",
    "trajectory_points": "a task's Trajectory, machine path and drawer events",
    "trajectory_tasks": "a task's Trajectory, machine path and drawer events",
    "trajectory_codes": "a task's Trajectory, machine path and drawer events",
    "starpulse_point_spend": "spend per state and per task",
    "starpulse_signal_folds": "task spend and the skill series on `/metrics`",
    "starpulse_signal_fold_parts": "the session ledger's next fold and task spend",
    "starpulse_task_sessions": "task spend",
    "starpulse_task_phase_spend": "task spend norms",
    "starpulse_tasks": "the Board and task views",
    "starpulse_task_criteria": "the task view and the task actor",
    "starpulse_task_comments": "the task view",
    "starpulse_board_keys": "task lookup by any of its names",
    "starpulse_machine_tasks": "the Board's lanes",
    "starpulse_milestones": "the milestone views",
    "starpulse_snapshot_deltas": "the Board's change feed",
    "github_inbox": "the GitHub webhook consumer",
    "github_inbox_state": "the GitHub inbox's delivery position",
    "github_reconcile_state": "the GitHub reconcile cursor",
}


def unread(names: Iterable[str]) -> list[str]:
    """Those of `names` that name no reading feature; a dead table owes none."""
    return sorted(name for name in set(names) - set(READERS) if CLASSES.get(name) != "dead")


def unclassed(names: Iterable[str]) -> list[str]:
    return sorted(set(names) - set(CLASSES))


def definition(tables: Iterable[Table]) -> str:
    """The DDL that creates `tables` and their indexes: a column or index edit changes it."""
    tables = list(tables)
    return "\n".join(
        [str(CreateTable(table)) for table in tables]
        + sorted(str(CreateIndex(index)) for table in tables for index in table.indexes)
    )


def stamp_of(*inputs: str) -> str:
    """One digest of a family's definition and fold inputs."""
    return hashlib.sha256("\x00".join(inputs).encode()).hexdigest()


def _key(family: str) -> str:
    return f"derived_stamp:{family}"


def is_stamped(db: Connection, family: str, stamp: str) -> bool:
    """Whether the family's tables were folded under `stamp`: a store with no stamp row was not."""
    return db.execute(select(settings.c.value).where(settings.c.key == _key(family))).scalar() == stamp


def clear_stamp(db: Connection, family: str) -> None:
    """Drop the family's stamp: the first write of a refold, which takes the write lock and opens the transaction its
    DDL then runs in, so the tables are swapped in whole or not at all."""
    db.execute(delete(settings).where(settings.c.key == _key(family)))


def swap(db: Connection, family: str, tables: Sequence[Table]) -> None:
    """Drop `tables` and create them again from their metadata, empty, in the caller's transaction: the stamp goes
    first, so the transaction is open before the DDL."""
    clear_stamp(db, family)
    metadata = tables[0].metadata
    metadata.drop_all(db, tables=tables)
    metadata.create_all(db, tables=tables)


def write_stamp(db: Connection, family: str, stamp: str) -> None:
    """Record `stamp` as the one the family was folded under, in the transaction that swaps its tables in."""
    db.execute(insert(settings).values(key=_key(family), value=stamp, updated_at=time.time()))


def stamped(engine: Engine, family: str, tables: Sequence[Table], *inputs: str) -> bool:
    """Whether the family holds the stamp of the definition of `tables` and `inputs`."""
    with engine.connect() as db:
        return is_stamped(db, family, stamp_of(definition(tables), *inputs))


def empty_unless_stamped(engine: Engine, family: str, tables: Sequence[Table], *inputs: str) -> None:
    """Create `tables` again, empty, unless the family holds the stamp of their definition and `inputs`: a family whose
    owner fills it again as it runs. A family stamped so is left as it is."""
    if stamped(engine, family, tables, *inputs):
        return
    with engine.begin() as db:
        swap(db, family, tables)
        write_stamp(db, family, stamp_of(definition(tables), *inputs))
