"""Every StarPulse table's class.

A durable table holds rows no event rebuilds, the task rows among them: only a migration changes them; a derived
one is dropped, created and refolded by its owner; an
ephemeral one is rewritten by its owner while it runs; a dead one nothing writes or reads, left declared until the
baseline squash drops it. The search, facets and vectors tables are created outside this chain and left out.
"""

from collections.abc import Iterable

KINDS = ("durable", "derived", "ephemeral", "dead")
CLASSES: dict[str, str] = {
    "accounts": "durable",
    "actor_history": "durable",
    "adapter_config": "durable",
    "board_ends": "derived",
    "check_results": "durable",
    "documents": "durable",
    "event_outbox": "ephemeral",
    "github_pulls": "durable",
    "harness_config": "durable",
    "harnesses": "durable",
    "machine_active": "durable",
    "machine_event_old_states": "durable",
    "machine_events": "durable",
    "machine_geometry": "derived",
    "machine_states": "durable",
    "machine_tasks": "durable",
    "machine_versions": "durable",
    "machines": "durable",
    "milestones": "durable",
    "policies": "durable",
    "policy_states": "durable",
    "policy_versions": "durable",
    "pull_requests": "durable",
    "roles": "durable",
    "run_errors": "ephemeral",
    "run_history": "durable",
    "runs": "derived",
    "scheduler_settings": "durable",
    "scheduler_status": "ephemeral",
    "session_profile_history": "durable",
    "session_tasks": "durable",
    "spend_norms": "derived",
    "spend_record_phases": "derived",
    "spend_records": "derived",
    "spend_step_medians": "derived",
    "spend_weights": "derived",
    "spend_writes": "ephemeral",
    "task_acceptance_criteria": "durable",
    "task_comments": "durable",
    "task_counters": "durable",
    "task_kind_paths": "durable",
    "task_kinds": "durable",
    "task_links": "durable",
    "task_proofs": "durable",
    "task_relations": "durable",
    "task_spend": "durable",
    "task_state_changes": "durable",
    "task_types": "durable",
    "task_wait_criteria": "durable",
    "task_waits": "durable",
    "tasks": "durable",
    "ui_preferences": "durable",
    "validation_profile": "durable",
    "workflows": "derived",
    "working_lane": "derived",
    "workspaces": "durable",
}

#: The tables with a column naming a task that the prune of a Done task leaves, by the reason each stays; every other
#: table naming one is in `readmodel.retention.naming_task`.
TASK_KEPT: dict[str, str] = {
    "runs": "its `task` is the TASK-N a run was started for, kept as text: a run outlives the task and no key ties it",
}

#: The `signal_folds` views declared unread: a migration may delete their rows, and no other view's, once the
#: release before it reads none of them.
UNREAD_VIEWS = frozenset(
    {
        "counted_steps",
        "steps",
    }
)

#: The key-store names declared unread, by table (none now): a migration may delete their rows, and no other's, once the
#: release before it names none of them in a module that reads the table. A term ending `*` is a prefix.
UNREAD_KEYS: dict[str, frozenset[str]] = {}

#: The `task_links` roles declared unread (none now): a migration may delete their rows, and no other role's, once the
#: release before it neither reads nor writes them.
UNREAD_ROLES = frozenset[str]()


#: The feature that reads each kept table, so a table nothing needs is not kept. One read only by a script outside this
#: package names the script.
READERS: dict[str, str] = {
    "accounts": "the `id` `GET /api/v1/accounts` answers",
    "actor_history": "`GET /api/v1/actor/history` and the task actor, which closes the actions a restart cut off",
    "adapter_config": "the adapters the Admin API configures and the config loader runs",
    "board_ends": "each write and read that asks whether a task's state ends it, and the milestone triggers",
    "check_results": "`GET /api/v1/tasks/{id}/checkResults`",
    "documents": "the board's doc reads",
    "event_outbox": "the event log's publish to JetStream",
    "github_pulls": "the GitHub adapter's pull request working values",
    "harness_config": "the harness config an operator kept",
    "harnesses": "the `id` `GET /api/v1/harnesses` answers",
    "machine_active": "the machine registry",
    "machine_event_old_states": "the downgrade of revision d6f1b9c3a7e2, which puts each corrected entry's old state back",
    "machine_events": "machine state, lane history, the board import and session delivery",
    "machine_geometry": "the Star Map's levels, which a start holds",
    "machine_states": "the machine record's state ids",
    "machine_tasks": "the Board's lanes",
    "machine_versions": "the machine registry",
    "machines": "the machine registry",
    "milestones": "the milestone views",
    "policies": "the policy registry",
    "policy_states": "the policy registry, by the state ids its Transition hooks named",
    "policy_versions": "the policy registry",
    "pull_requests": "the task's pull request state",
    "roles": "the role list the API serves, and the machine write that checks a state's role",
    "run_errors": "the jobs read and the Board writer's error banner",
    "run_history": "the Run read model's refold",
    "runs": "the pushed workflows the runs worker draws at start",
    "scheduler_settings": "the scheduler's switch, harness, caps, quiet hours and limits",
    "scheduler_status": "the scheduler read, the admin read and the scheduler stream",
    "session_profile_history": "the sessions reads, which return each session's changes of model and effort",
    "session_tasks": "billing a session's spend to its dispatched task",
    "spend_norms": "the norm a task's spend is weighed against, by `GET /api/v1/spend`",
    "spend_record_phases": "the phases of each record in the `FULL` view of `GET /api/v1/spend`",
    "spend_records": "what each finished task spent beside its norm, by `GET /api/v1/spend`",
    "spend_step_medians": "the step medians a task with no record is weighed against, by the single spend read",
    "spend_weights": "the recompute of a cell's norm and of its tasks' records",
    "spend_writes": "the spend writes of the last day, so one sent again counts once",
    "task_acceptance_criteria": "the task view and the task actor",
    "task_comments": "the task view",
    "task_counters": "the task view's next task number, and the write that raises it",
    "task_kind_paths": "the kind list read and apply",
    "task_kinds": "the kind list read and apply, and the policy save check",
    "task_links": "a task's links to pull requests and other refs",
    "task_proofs": "the task view and the task actor",
    "task_relations": "the relations list, the task's write rules and the demand-label rule",
    "task_spend": "a task's spend per state",
    "task_state_changes": "the history of a task's state changes and their reasons, which no route lists yet",
    "task_types": "the type list read and apply",
    "task_wait_criteria": "the task actor's release of a wait on one criterion, and the card that names it",
    "task_waits": "the task view, the Board's ready check and the task actor",
    "tasks": "the Board and task views",
    "ui_preferences": "the Admin page's display, theme and Board keeps",
    "validation_profile": "a reload, which keeps it when the named file is refused, and the doctor report",
    "workflows": "the pushed workflows the runs worker draws at start",
    "working_lane": "each read of a working task's phase, substate and skill",
    "workspaces": "`GET /api/v1/tasks/{id}/workspace`, the workspace actions and a condition on the workspace",
}


def unread(names: Iterable[str]) -> list[str]:
    """Those of `names` that name no reading feature; a dead table owes none."""
    return sorted(name for name in set(names) - set(READERS) if CLASSES.get(name) != "dead")


def unclassed(names: Iterable[str]) -> list[str]:
    return sorted(set(names) - set(CLASSES))
