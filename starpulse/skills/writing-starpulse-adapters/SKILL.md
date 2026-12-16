---
name: writing-starpulse-adapters
description: Connects a tracker, harness or scheduler to StarPulse by writing and testing an adapter against its machine-events or runs contract. Use when asked to push lifecycle events or runs into StarPulse. Not for a Linear or GitHub tracker, since StarPulse offers no board contract.
---

# Writing StarPulse Adapters

An adapter produces one of two records for StarPulse. The models are in `starpulse.contracts`, and each has a JSON
Schema under `starpulse/schemas/`. Unknown fields are an error, so a misspelt one is refused rather than lost.

| Contract | Record | Written to |
|---|---|---|
| `machine-events` | `MachineEvent`: `machine`, `event`, exactly one of `task` or `run`, `actor`, `time` (epoch seconds), optionally `source` and `data` (set by a producer sending through `starpulse event emit`, see docs/sources.md) | the CloudEvents ingest; an adapter in the server process appends to `machine:events` |
| `run-events` | `RunEvent`: `event`, `workflow`, `time`, and for a run `run_id` and `status`; the facts of a Jobs row or of a workflow | a runs adapter's `RunEventsSink.emit`, or a run or workflow CloudEvent posted to the ingest |
| `runs` | `Dag`: `name`, `status`, `runId`, `startedAt`, `finishedAt`, `steps` | an adapter that still reports whole lists through `RunsSink.set_dags` |

Pick the contract first: a hook that says a task moved is machine events, a scheduler is runs. The board is not a
contract: StarPulse serves its native Markdown board directly, and pluggable boards are withdrawn until a second tracker is
planned (ADR: Pluggable boards are withdrawn).

## Test an adapter with the kit

1. Subclass the kit for the contract: `MachineEventsAdapterKit`, `RunEventsAdapterKit` or `RunsAdapterKit`, from
   `starpulse.runtime.adapter_kit`.
2. Declare `keys = TaskKeys(...)` and `branches = {"feature/PROJ-1-add-x": "PROJ-1", "main": None}`, with a branch that
   names a task and one that names none. A machine-events kit also declares `machines`.
3. Override `produce()` to return the records your adapter writes, as plain dicts shaped as the schema. A runs adapter
   that reports concurrency pools also overrides `produce_pools()`; each `Dag.pool` must name one of them. An events
   adapter overrides `produce()` to drive the adapter on a scheduler fixture and return the events its sink took, and
   `reported()` to return the whole-list `Dag` records the same fixture shows; the kit fails events that fold to other
   Jobs rows than the report, and a run the fixture shows that no event recorded.
4. Run `pytest`. The kit checks each record against the contract, its keys and branches, and that StarPulse places it.

Done when every kit check passes against records your adapter actually produced.

## Post machine events and runs to the ingest

The ingest (`starpulse event emit`, over NATS JetStream) is the one write path for machine events and for runs, from a cron line, a systemd
unit, a CI job or a scheduler hook. It needs no Redis and no access to the database. Declare the producer in the server's
config, with its token in the environment (docs/serving.md):

```toml
[[producers]]
name = "ci-bot"              # the CloudEvents `source`
token_env = "CI_BOT_TOKEN"   # the variable holding its bearer token
machines = ["delivery"]      # the machines it may write; a run-only producer leaves out `machines` and `actors`
actors = ["ci"]
```

Send a CloudEvent with the producer's bearer token. A machine event carries `machine`, `type` (the event), `actor` and exactly one
of `subject` (the task) or `run`. A run is a Step event: `type` `StepStarted` or `StepFinished`, `subject` the run's id,
and `data` holding `workflow`, `status` (`not_started`, `queued`, `running`, `succeeded`, `failed`, `aborted` or `skipped`),
and for a step's entry `step` with `depends` naming the steps it waits on. The run is drawn as `pushed/<source>/<workflow>`.

```sh
starpulse event emit --source ci-bot --type StepStarted --subject r1 --token-env CI_BOT_TOKEN \
  --data workflow=nightly --data status=running
```

Exit 0 means the stream holds the event; a repeated `id` from one source is written once. The server logs and drops one it
refuses (a missing or wrong token, another producer's `source`, machine or actor, an event its machine does not declare),
and delivers it again while the database is unreachable. A missing entry never means the run failed.

A scheduler worth a full adapter is a `[[runs]]` instance (`name`, `type`, `url`, and `start_url`, the runner's page where a run starts, which the jobs page links) whose module offers
`follow(url, runs, group)`. It reports only the changes it observes, as run events and workflow events through
`RunEventsSink.emit(event)` (a `RunEvent` without its `instance`; each run event carries the facts of a Jobs row it knows, and a
workflow event, `WorkflowDeclared` or `WorkflowChanged`, its `schedule`, `pool`, `rerun` and `start_url`), and shows why it cannot read
its scheduler with `RunEventsSink.set_error(error)`. `emit` answers false when the Run History did not take the event: keep what
you last emitted, so the next reading emits the change again. An adapter that still reports whole lists calls
`RunsSink.set_dags(dags, error, pools, cpu)` (a `Dag` lists its running and queued runs in `active`,
`pools` is the list of concurrency pools, empty when the scheduler has none, and `cpu` is
`{"share": 0..1, "cores": N}`, the share of all the host's cores the scheduler's units used since the last reading, or `None`);
its workflows are drawn as `<name>/<workflow>`. A `Dag` also carries its `schedule` (cron expressions, empty when it is
started by hand), no `stats` (a `Dag` that sends one is refused: StarPulse computes the runs, hours, median, p95 and failure share
of the last seven days from the Run History), `rerun` (`key`, `repeats`, `step`: what the workflow declares about a rerun
repeating its effects; `None` when it declares nothing), and each `Step` its `precondition`, its `lock` and its `last` outcomes
(up to five, newest first). The fields are required but nullable, so an adapter that has no value sends `None`, and the
adapter kit fails one that leaves a field out.

## Check it

Run `starpulse config check` for the effective config and `starpulse doctor` for each adapter, reading each failing
check's `reason`. Done when `ok` is true for both.
