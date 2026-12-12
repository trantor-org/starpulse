"""Every StarPulse table's class.

A durable table holds rows no event rebuilds, the task rows among them: only a migration changes them; a derived
one is dropped, created and refolded by its owner; an
ephemeral one is rewritten by its owner while it runs; a dead one nothing writes or reads, left declared until the
baseline squash drops it. The search, facets and vectors tables are created outside this chain and left out.
"""

from collections.abc import Iterable

KINDS = ("durable", "derived", "ephemeral", "dead")
CLASSES: dict[str, str] = {
    "adapter_config": "durable",
    "checkpoints": "durable",
    "documents": "durable",
    "event_outbox": "ephemeral",
    "harness_config": "durable",
    "machine_active": "durable",
    "machine_events": "durable",
    "machine_states": "durable",
    "machine_tasks": "durable",
    "machine_versions": "durable",
    "machines": "durable",
    "milestones": "durable",
    "policies": "durable",
    "policy_states": "durable",
    "policy_versions": "durable",
    "pull_requests": "durable",
    "retired_tasks": "durable",
    "scheduler_settings": "durable",
    "session_tasks": "durable",
    "stream_events": "durable",
    "task_comments": "durable",
    "task_criteria": "durable",
    "task_dependencies": "durable",
    "task_links": "durable",
    "task_spend": "durable",
    "tasks": "durable",
    "ui_preferences": "durable",
    "worker_state": "ephemeral",
}

#: The tables with a column naming a task that the prune of a Done task leaves, by the reason each stays; every other
#: table naming one is in `readmodel.retention.naming_task`.
TASK_KEPT: dict[str, str] = {}

#: The `signal_folds` views declared unread: a migration may delete their rows, and no other view's, once the
#: release before it reads none of them.
UNREAD_VIEWS = frozenset(
    {
        "counted_steps",
        "steps",
    }
)

#: The `worker_state` names and `checkpoints` names declared unread, by table: a migration may delete
#: their rows, and no other's, once the release before it names none of them in a module that reads the table. A term ending `*` is a
#: prefix.
UNREAD_KEYS = {
    "checkpoints": frozenset(
        {
            "derived-stamp:*",
            "read-model:machine-tasks",
            "read-model:search-comments",
            "read-model:tasks",
        }
    ),
    "worker_state": frozenset(
        {
            "pulls.cursor",
            "pulls.task_actor_checkpoint",
        }
    ),
}


#: The feature that reads each kept table, so a table nothing needs is not kept. One read only by a script outside this
#: package names the script.
READERS: dict[str, str] = {
    "adapter_config": "the adapters the Admin API configures and the config loader runs",
    "checkpoints": "each log reader's resume position and each derived family's stamp",
    "documents": "the board's doc reads",
    "event_outbox": "the event log's publish to JetStream",
    "harness_config": "the harness config an operator kept",
    "machine_active": "the machine registry",
    "machine_events": "machine state, lane history, the board import and session delivery",
    "machine_states": "the machine record's state ids",
    "machine_tasks": "the Board's lanes",
    "machine_versions": "the machine registry",
    "machines": "the machine registry",
    "milestones": "the milestone views",
    "policies": "the policy registry",
    "policy_states": "the policy registry, by the state ids its Transition hooks named",
    "policy_versions": "the policy registry",
    "pull_requests": "the task's pull request state",
    "retired_tasks": "task reads of a retired task",
    "scheduler_settings": "the scheduler's switch, harness, caps, quiet hours and limits",
    "session_tasks": "billing a session's spend to its dispatched task",
    "stream_events": "the event store's optimistic-concurrency writes and projections",
    "task_comments": "the task view",
    "task_criteria": "the task view and the task actor",
    "task_dependencies": "the task view, the Board's ready check and the task actor",
    "task_links": "a task's links to pull requests and other refs",
    "task_spend": "a task's spend per state",
    "tasks": "the Board and task views",
    "ui_preferences": "the Admin page's display, theme and Board keeps",
    "worker_state": "worker status and the series `/metrics` relays",
}


def unread(names: Iterable[str]) -> list[str]:
    """Those of `names` that name no reading feature; a dead table owes none."""
    return sorted(name for name in set(names) - set(READERS) if CLASSES.get(name) != "dead")


def unclassed(names: Iterable[str]) -> list[str]:
    return sorted(set(names) - set(CLASSES))
