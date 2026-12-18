"""The runs stream contract: one entry when a workflow run or one of its steps starts or ends, or a workflow is declared or changes.

The CloudEvents ingest writes it, so a workflow needs no adapter to be seen. It appends each entry to the Run History in
the transaction that publishes it (`runs.adapters.outbound.run_history`), so an entry the stream holds is one the history
holds.

Each entry carries `event_id` plus these fields (absent when empty): `time` (epoch seconds), `event` (`StepStarted`
or `StepFinished`), `workflow`, `run_id`, `status` (one of `contracts.RunStatus`), and, for a step's entry,
`step` (its name) and `depends` (a JSON list of the step names it waits on). A run's or step's entry may add the facts
a Jobs row draws, each when known: `task`, `pr`, `commit`, `attempt`, `failure`, `url`, `raw` (the engine's own status
of the run, or of the step when the entry names one, which an entry's status replaces: one without `raw` leaves none),
`params` (the run's `KEY=value` parameters by name) and for a step's entry `started`, when the step started (epoch
seconds); a step's `StepStarted` without it that repeats the step's status keeps the start the step has. A workflow's
entry (`WorkflowDeclared`, which sets what it carries and resets the rest, or `WorkflowChanged`, which sets only what
it carries) names the `workflow`, no `run_id`, and adds `schedule`, `pool`, `rerun` and `start_url`. An entry the
ingest wrote also carries `instance`, the producer that posted it: it is that instance's, so another instance's reader
ignores it.
"""

from collections.abc import Mapping
from typing import Any

STREAM = "runs:events"
#: The stream the Woodpecker adapter writes, one entry per pipeline state change of any repository its token lists:
#: `repository`, `number`, `event`, `status`, `commit` and `workflows` (each `name` and `state`), in the server's words.
PIPELINES = "runs:pipelines"
#: The Runs glossary's Step events; a run's own entry names no `step`.
EVENTS = ("StepStarted", "StepFinished")
#: The events that declare a workflow or change what is known of it, which name no run.
WORKFLOW_EVENTS = ("WorkflowDeclared", "WorkflowChanged")
#: The facts a run's entries may carry beside its status.
RUN_FACTS = ("task", "pr", "commit", "attempt", "failure", "url", "raw", "params")
#: The facts a workflow's entries carry.
WORKFLOW_FACTS = ("schedule", "pool", "rerun", "start_url")
#: What a workflow event's null fact clears to: the blank its row holds; a `rerun` is nullable, so it clears to none.
_BLANKS = {"schedule": list, "pool": str, "start_url": str}


def resync_topic(instance: str) -> str:
    """The core topic that asks `instance`'s adapter to list its source again: a signal outside the event log, which a
    producer in any process sends and the adapter's follower hears."""
    return f"runs-resync-{instance}"


def entry(
    event: str,
    workflow: str,
    run_id: str | None,
    status: str | None,
    *,
    now: float,
    step: str | None = None,
    depends: list[str] | None = None,
    instance: str | None = None,
    facts: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One stream entry for `event`; `step` and `depends` make a Step event a step's rather than the run's, `instance`
    an ingested one's, and `facts` add what is known of the run or workflow: a run's that are not None, and a workflow
    event's own facts even when None, which clear what an earlier event set to the fact's blank."""
    return {
        "time": now,
        "event": event,
        "workflow": workflow,
        **({"run_id": run_id} if run_id else {}),
        **({"status": status} if status else {}),
        **({"step": step} if step else {}),
        **({"depends": depends} if depends else {}),
        **({"instance": instance} if instance else {}),
        **{
            key: _BLANKS[key]() if value is None and key in _BLANKS else value
            for key, value in (facts or {}).items()
            if value is not None or (event in WORKFLOW_EVENTS and key in WORKFLOW_FACTS)
        },
    }
