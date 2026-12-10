"""Every StarPulse table's class, and the stamps a refolded family of tables is recorded under.

A durable table holds rows no event rebuilds, the task rows among them: only a migration changes them; a derived
one is dropped, created and refolded when its family's stamp changes; an
ephemeral one is rewritten by its owner while it runs; a dead one nothing writes or reads, left declared until the
baseline squash drops it. The search, facets and vectors tables are created outside this chain and left out.
"""

import hashlib
import time
from collections.abc import Iterable

from sqlalchemy import Connection, delete, insert, select

from starpulse.event_log.tables import checkpoints

KINDS = ("durable", "derived", "ephemeral", "dead")
_DURABLE = (
    "machine_events",
    "tasks",
    "task_criteria",
    "task_comments",
    "machine_tasks",
    "stream_events",
    "checkpoints",
    "settings",
    "adapter_config",
    "scheduler_runs",
    "retired_tasks",
    "pull_requests",
    "machine_versions",
    "machine_active",
    "session_tasks",
    "task_links",
    "doc_index",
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
    "policy_versions",
    "policy_states",
)
CLASSES: dict[str, str] = {
    **dict.fromkeys(_DURABLE, "durable"),
    **dict.fromkeys(("worker_state", "event_outbox"), "ephemeral"),
    **dict.fromkeys(("action_runs", "lane_changes", "traces"), "dead"),
}

#: The `signal_folds` views declared unread: a migration may delete their rows, and no other view's, once the
#: release before it reads none of them.
UNREAD_VIEWS = frozenset({"counted_steps", "steps"})

#: The `settings` keys, `worker_state` names and `checkpoints` names declared unread, by table: a migration may delete
#: their rows, and no other's, once the release before it names none of them in a module that reads the table. A term ending `*` is a
#: prefix.
UNREAD_KEYS = {
    "settings": frozenset(
        {
            "skill_cost_cursor",
            "slice_metrics_cursor",
            "signal_folds_revision",
            "task_spend_cursor",
            "conformance:checkpoint",
            "derived_stamp:*",
            "github_inbox_carried",
            "comment_parity_reconciled",
            "event_log_archive_restored",
            "migrate_parity_ledger",
        }
    ),
    "worker_state": frozenset({"pulls.cursor", "pulls.task_actor_checkpoint"}),
    "checkpoints": frozenset({"read-model:tasks", "read-model:machine-tasks", "read-model:search-comments"}),
}


#: The feature that reads each kept table, so a table nothing needs is not kept. One read only by a script outside this
#: package names the script.
READERS: dict[str, str] = {
    "machine_events": "machine state, lane history, the board import and session delivery",
    "stream_events": "the event store's optimistic-concurrency writes and projections",
    "checkpoints": "each log reader's resume position and each derived family's stamp",
    "settings": "operator settings",
    "worker_state": "worker status and the series `/metrics` relays",
    "scheduler_runs": "scheduler admission and its run metrics",
    "retired_tasks": "task reads of a retired task",
    "pull_requests": "the task's pull request state",
    "machine_versions": "the machine registry",
    "machine_active": "the machine registry",
    "machines": "the machine registry",
    "machine_states": "the machine record's state ids",
    "policies": "the policy registry",
    "policy_versions": "the policy registry",
    "adapter_config": "the adapters the Admin API configures and the config loader runs",
    "policy_states": "the policy registry, by the state ids its Transition hooks named",
    "event_outbox": "the event log's publish to JetStream",
    "session_tasks": "billing a session's spend to its dispatched task",
    "task_links": "a task's pull request links",
    "doc_index": "the board's doc reads",
    "stays": "time and spend per state",
    "trajectory_points": "a task's Trajectory, machine path and drawer events",
    "trajectory_tasks": "a task's Trajectory, machine path and drawer events",
    "trajectory_codes": "a task's Trajectory, machine path and drawer events",
    "point_spend": "spend per state and per task",
    "tasks": "the Board and task views",
    "task_criteria": "the task view and the task actor",
    "task_comments": "the task view",
    "machine_tasks": "the Board's lanes",
    "milestones": "the milestone views",
    "github_inbox": "the GitHub webhook consumer",
    "github_inbox_state": "the GitHub inbox's delivery position",
    "github_reconcile_state": "the GitHub reconcile cursor",
}


def unread(names: Iterable[str]) -> list[str]:
    """Those of `names` that name no reading feature; a dead table owes none."""
    return sorted(name for name in set(names) - set(READERS) if CLASSES.get(name) != "dead")


def unclassed(names: Iterable[str]) -> list[str]:
    return sorted(set(names) - set(CLASSES))


def stamp_of(*inputs: str) -> str:
    """One digest of a family's definition and fold inputs."""
    return hashlib.sha256("\x00".join(inputs).encode()).hexdigest()


def _key(family: str) -> str:
    return f"derived-stamp:{family}"


def is_stamped(db: Connection, family: str, stamp: str) -> bool:
    """Whether the family's tables were folded under `stamp`: a store with no stamp row was not."""
    return db.execute(select(checkpoints.c.state).where(checkpoints.c.name == _key(family))).scalar() == stamp


def clear_stamp(db: Connection, family: str) -> None:
    """Drop the family's stamp: the first write of a refold, which takes the write lock and opens the transaction its
    DDL then runs in, so the tables are swapped in whole or not at all."""
    db.execute(delete(checkpoints).where(checkpoints.c.name == _key(family)))


def write_stamp(db: Connection, family: str, stamp: str) -> None:
    """Record `stamp` as the one the family was folded under, in the transaction that swaps its tables in."""
    db.execute(insert(checkpoints).values(name=_key(family), position=0, state=stamp, saved_at=time.time()))
