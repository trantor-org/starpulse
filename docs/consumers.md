# Build a consumer

StarPulse produces events and records; it does not own what you do with them. A consumer, such as a dashboard feed,
an alert or a report, reads what StarPulse publishes and keeps its own store:

- The events: every entry the event log takes is published to the JetStream stream `starpulse-events-<board>`
  (subject `events.<stream>`), which a standard bus client reads.
- The schema files: one JSON Schema for each record, `<contract>.schema.json`, shipped in the installed `starpulse`
  package folder. A consumer reads the files, or copies them, and imports nothing from StarPulse.
- The [HTTP API](public-surface.md#public-surface) and the `starpulse` command line's reads.

A consumer never reads the history store's tables, a board's files or a private stream: those change without notice.
When a consumer needs a field a record lacks, the field is added to the record.

## Streams

| Stream | Contract | One entry is |
|---|---|---|
| `machine:events` | `machine-events` | a lifecycle machine's event for a task or run; a producer's CloudEvent adds `source` and `data` ([Connect sources](sources.md)) |
| `board:lanes` | `lane-events` | a task entering a Board lane, with its team, milestone and labels, and the actor, session and harness of a server write that moved it |
| `runs:events` | `run-events` | a workflow run, or one of its steps, starting or ending, or a workflow declared or changed |
| `runs:pipelines` | `pipeline-events` | a CI pipeline's status or a workflow's state changing, as the Woodpecker runs adapter reads it ([Connect sources](sources.md)) |
| `task:link-requests` | `link-requests` | a session's ask that a pull request be linked to, or unlinked from, its task |
| `task:cite-requests` | `cite-requests` | the pull requests a task's `REFERENCE` document names, for the task actor to link |
| `task:intents` | `start-intents` | a hand-started session's intent to take its task |
| `task:moments` | `task-moments` | a task Event raised for the policies bound to it, or `OverNorm`, which no Event made |
| `task:pruned` | `pruned-tasks` | the ids of one batch of tasks the retention prune ([command line](cli.md)) deleted, committed with the deletion; a run writes one entry for each batch of up to 200, and none when it deletes no task |

A message is a JSON body with the entry's `id`, `stream`, `event_id`, `at` and its record as `fields`, which validates
against the schema file of its stream's contract. `event_id` is the entry's idempotency key and `at` is when the log
took it. The records here are those of an instance's log.

The NATS bridge publishes a `board:lanes`, `machine:events` or `runs:pipelines` entry as a `bridge-messages` body: the
entry's `event_id`, `stream`, `at` and its record as `fields`.

## References

A pull request, a commit, a session, a CI pipeline run and a test module are named by a typed reference: `change-ref`,
`commit-ref`, `session-ref`, `pipeline-ref` and `test-ref`, each with its `kind`, the configured `adapter` instance and
an opaque `id` StarPulse never parses (`change`, `github`, `owner/repo:10702`).

## The follow loop

Declare a durable consumer on the stream, read the messages it holds, write each entry into your own store and ack the
message once the store has committed. A crash between the commit and the ack hands the message again, and the entry's
`event_id` as the store's key keeps it from being copied twice, so a restart resumes where the consumer stopped with no
cursor file of its own to lose.

The stream keeps a message only while a durable consumer filters its subject, so declare your consumer before the
entries you want are written. The loop below does that with [`nats-py`](https://github.com/nats-io/nats.py) and
[`jsonschema`](https://github.com/python-jsonschema/jsonschema) (`uv add nats-py jsonschema`), filtering the
streams above, and prints each entry it stored. Run it with the server's `[bridge]` address and board and the folder
that holds the schema files:

```bash
python follow.py nats://127.0.0.1:4222 default path/to/site-packages/starpulse
```

```python
import asyncio
import json
import sqlite3
import sys
from pathlib import Path

import jsonschema
import nats
from nats.js.api import AckPolicy, ConsumerConfig

# The contract of each stream, as its schema file is named.
CONTRACTS = {
    "machine:events": "machine-events",
    "board:lanes": "lane-events",
    "runs:events": "run-events",
    "runs:pipelines": "pipeline-events",
    "task:link-requests": "link-requests",
    "task:cite-requests": "cite-requests",
    "task:intents": "start-intents",
    "task:moments": "task-moments",
    "task:pruned": "pruned-tasks",
}


async def follow(url: str, board: str, schemas: Path) -> None:
    checks = {
        stream: jsonschema.Draft202012Validator(json.loads(next(schemas.rglob(f"{name}.schema.json")).read_text()))
        for stream, name in CONTRACTS.items()
    }
    sink = sqlite3.connect("events.sqlite")
    sink.execute(
        "CREATE TABLE IF NOT EXISTS events ("
        "event_id TEXT PRIMARY KEY, stream TEXT NOT NULL, at REAL NOT NULL, record TEXT NOT NULL)"
    )
    jetstream = (await nats.connect(url)).jetstream()
    events = f"starpulse-events-{board}"
    wanted = ConsumerConfig(
        durable_name="my-sink",
        filter_subjects=[f"events.{stream}" for stream in CONTRACTS],
        ack_policy=AckPolicy.EXPLICIT,
    )
    await jetstream.add_consumer(events, config=wanted)
    inbox = await jetstream.pull_subscribe_bind("my-sink", events)
    print("following", file=sys.stderr, flush=True)
    while True:
        try:
            messages = await inbox.fetch(50, timeout=5)
        except TimeoutError:
            continue
        for message in messages:
            entry = json.loads(message.data)
            checks[entry["stream"]].validate(entry["fields"])
            with sink:
                sink.execute(
                    "INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?)",
                    (entry["event_id"], entry["stream"], entry["at"], json.dumps(entry["fields"])),
                )
            await message.ack()
            print(json.dumps(entry), flush=True)


if __name__ == "__main__":
    asyncio.run(follow(sys.argv[1], sys.argv[2], Path(sys.argv[3])))
```

- **Delivery is at least once.** A message the consumer did not ack within its `ack_wait` comes again, and one that
  arrived while the consumer was down waits for it. Key your store on `event_id`, as above.
- **The stream holds no history.** A consumer sees the entries written after it was declared; the history is the
  history store's records, which the `starpulse` command line and the HTTP API read.
- **A record that fails validation** raises before it commits and before the ack, so the store never holds a record the
  schema rejects. Report it: the package's own producers write only valid records.

## The bridge's subjects

A consumer of the bridge's subjects (`starpulse.<board>.…`, for example `task.*.moved` or `alert-notice.>`) declares
the same kind of durable consumer on the stream `starpulse-<board>`, and reads the same loop.

- **Set `ack_wait` and `max_deliver` on purpose.** An entry still unsettled after `max_deliver` deliveries is dropped.
- **A given-up event is recorded** by the bridge, for any durable consumer of the bridge's stream or the events stream:
  it counts `starpulse_bridge_given_up_total{stream,consumer}` on `/metrics` and logs the consumer, the stream and the
  stream sequence. It hears the server's max-deliveries advisory, which the server sends at the consumer's next pull
  after the last delivery failed. The advisory is not stored, so one sent while the bridge is down goes unrecorded.
  Nothing redelivers or copies the event, but giving up does not delete it: it can be read from its stream by that
  sequence until the stream's retention removes it.
- A new consumer starts at everything the stream still holds (`deliver_policy` `all`) or only at what follows (`new`).

## Query the sink

Your store is plain SQL, so the dashboards it feeds are yours to shape. Here, how many tasks entered each lane:

```sql
SELECT json_extract(record, '$.lane') AS lane, COUNT(*) AS entries
FROM events
WHERE stream = 'board:lanes'
GROUP BY lane;
```
