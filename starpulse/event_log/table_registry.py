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


FAMILIES: dict[str, Family] = {
    "snapshots": Family(("snapshot_deltas",), ("tasks",)),
    "task_spend": Family(("task_sessions", "task_phase_spend"), ("signal_folds", "signal_fold_parts")),
}
_DURABLE = (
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
) + (  # the inbox's names are the readers' own
    "github_inbox",
    "github_inbox_state",
    "github_reconcile_state",
    "trajectory_points",
    "trajectory_tasks",
    "trajectory_codes",
    "machines",
    "machine_states",
    "policies",
    "policy_writes",
    "policy_states",
    "action_runs",
)
CLASSES: dict[str, str] = {
    **dict.fromkeys(_DURABLE, "durable"),
    **dict.fromkeys((t for family in FAMILIES.values() for t in family.tables), "derived"),
    **dict.fromkeys(("worker_state",), "ephemeral"),
    **dict.fromkeys(("leases",), "dead"),
}

#: The `signal_folds` views declared unread: a migration may delete their rows, and no other view's, once the
#: release before it reads none of them.
UNREAD_VIEWS = frozenset({"counted_steps", "steps"})


#: The feature that reads each kept table, so a table nothing needs is not kept. One read only by a script outside this
#: package names the script.
READERS: dict[str, str] = {
    "events": "Task History and the log's followers",
    "machine_events": "machine state, conformance and session delivery",
    "latest_events": "the Board's newest holder and machine facts",
    "lane_changes": "lane history, conformance replay and the board import",
    "learned_steps": "run graphs drawn from the steps seen",
    "stream_events": "the event store's optimistic-concurrency writes and projections",
    "checkpoints": "each log reader's resume position",
    "settings": "operator settings and reader cursors",
    "worker_state": "worker status and the series `/metrics` relays",
    "scheduler_runs": "scheduler admission and its run metrics",
    "retired_tasks": "task reads of a retired task",
    "pull_requests": "the task's pull request state",
    "machine_versions": "the machine registry",
    "machine_active": "the machine registry",
    "machines": "the machine registry",
    "machine_states": "the machine record's state ids",
    "policies": "the policy registry",
    "policy_writes": "the policy registry",
    "policy_states": "the policy registry, by the state ids its Transition hooks named",
    "action_runs": "the policy runner, and the record of what each binding did to a task",
    "policy_versions": "the policy store",
    "policy_active": "the policy store",
    "session_tasks": "billing a session's spend to its dispatched task",
    "task_links": "a task's pull request links",
    "daily_report": "the daily report",
    "doc_index": "the board's doc reads",
    "traces": "the task trace",
    "stays": "time and spend per state",
    "trajectory_points": "a task's Trajectory, machine path and drawer events",
    "trajectory_tasks": "a task's Trajectory, machine path and drawer events",
    "trajectory_codes": "a task's Trajectory, machine path and drawer events",
    "point_spend": "spend per state and per task",
    "signal_folds": "task spend and the skill series on `/metrics`",
    "signal_fold_parts": "the session ledger's next fold and task spend",
    "task_sessions": "task spend",
    "task_phase_spend": "task spend norms",
    "tasks": "the Board and task views",
    "task_criteria": "the task view and the task actor",
    "task_comments": "the task view",
    "board_keys": "task lookup by any of its names",
    "machine_tasks": "the Board's lanes",
    "milestones": "the milestone views",
    "snapshot_deltas": "the Board's change feed",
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
