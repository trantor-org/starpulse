---
name: writing-starpulse-adapters
description: Connects a tracker, harness or scheduler to StarPulse by writing and testing an adapter against its machine-events or run-events contract. Use when asked to push lifecycle events or runs into StarPulse. Not for a Linear or GitHub tracker, since StarPulse offers no board contract.
---

# Writing StarPulse Adapters

An adapter is your own program. It runs as its own process and sends events to StarPulse by command or HTTP; it never
imports StarPulse, its test kit included. It produces one of two records, each with a JSON Schema
(`<contract>.schema.json`, shipped in the installed `starpulse` package folder). Unknown fields are an error, so a
misspelt one is refused rather than lost.

| Contract | Record | Sent as |
|---|---|---|
| `machine-events` | `machine`, `event`, exactly one of `task` or `run`, `actor`, `time` (epoch seconds), optionally `source` and `data` | a CloudEvent to the ingest |
| `run-events` | `event`, `workflow`, `time`, and for a run `run_id` and `status`; the facts of a Jobs row or of a workflow | a run or workflow CloudEvent to the ingest |

Pick the contract first: a hook that says a task moved is machine events, a scheduler is runs. The board is not a
contract: StarPulse serves its native Markdown board directly, and pluggable boards are withdrawn until a second tracker is
planned (ADR: Pluggable boards are withdrawn).

StarPulse's CLI is in its image: run each `starpulse` command below as
`docker compose -f <StarPulse's folder>/compose.yaml exec starpulse starpulse ...`, with `-e NAME` for each variable of
your shell it reads.

## Declare the adapter

The ingest takes events from a cron line, a systemd unit, a CI job or a scheduler hook, with no access to the database.
An adapter declares what its senders post: write its settings with `PATCH /api/v1/admin/adapters/<name>` (`job`,
`deploy`, `grafana`, `agent` or `github`), with its password in the server's environment (docs/sources.md):

```json
{"enabled": true, "settings": {"token_env": "CI_BOT_TOKEN", "machines": ["delivery"]}}
```

## Send events

Send a CloudEvent with the adapter's password as its bearer token: by command, `starpulse event emit`, which publishes
to the NATS JetStream ingest, or by HTTP, a post to an intake route (`/ingest/...`, described by `GET /api/openapi`)
where one takes your event. A machine event carries `machine`, `type` (the event), `actor` and exactly one of `subject`
(the task) or `run`. A run is a Step event: `type` `StepStarted` or `StepFinished`, `subject` the run's id, and `data`
holding `workflow`, `status` (`not_started`, `queued`, `running`, `succeeded`, `failed`, `aborted` or `skipped`), and
for a step's entry `step` with `depends` naming the steps it waits on. A workflow's own facts are `WorkflowDeclared` or
`WorkflowChanged` events (docs/sources.md).

```sh
docker compose -f <StarPulse's folder>/compose.yaml exec -e CI_BOT_TOKEN starpulse \\
  starpulse event emit --source ci-bot --type StepStarted --subject r1 --token-env CI_BOT_TOKEN \
  --data workflow=nightly --data status=running
```

Exit 0 means the stream holds the event; a repeated `id` from one source is written once. The server logs and drops one it
refuses (a missing or wrong token, a machine the adapter does not keep, an actor or event the machine does not declare),
and delivers it again while the database is unreachable. A missing entry never means the run failed.

The adapter's settings and its machines' events are its declaration: an event outside it is refused and counted on
`starpulse_sieve_events_total{rule="undeclared"}`. Only declared `data` fields are stored, and the rest are dropped; a
machine no adapter feeds keeps `sha`, `depth`, `verdict` and the fields its guards name.

A scheduler adapter reports only the changes it observes. Give each event the facts of a Jobs row it knows, and keep
what you last sent until `starpulse event emit` exits 0, so the next reading sends the change again.

## Test an adapter

Validate each record your adapter builds against its schema file with any JSON Schema library, then emit one to a
running server and read it back (the Jobs or board page, or `GET /api/v1`). Done when every event you emit appears.

## Check it

Run `starpulse config check` for the effective config and `starpulse doctor` for each adapter, reading each failing
check's `reason`. Done when `ok` is true for both.
