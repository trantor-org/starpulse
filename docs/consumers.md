# Build a consumer

StarPulse produces events and records; it does not own what you do with them. A consumer, such as a dashboard feed,
an alert or a report, reads the export contract and keeps its own store:

- The events stream: every entry the event log takes is published to the JetStream stream `starpulse-events-<board>`
  (subject `events.<stream>`), which a consumer of its own reads.
- `starpulse.contracts`: the record of every stream, as a pydantic model (`CONTRACTS`) and a JSON Schema
  (`SCHEMAS`, checked in under `starpulse/contracts/schemas/`, or in the owning context's folder, as `SCHEMA_PATHS` names), and
  `EVENT_STREAMS`, which names the contract of each stream.
- The `starpulse` command line's reads.

A consumer never reads the history store's tables, a board's files or a private stream: those change without notice.
When a consumer needs a field the contract lacks, the field is added to the contract.

## Streams

| Stream | Contract | One entry is |
|---|---|---|
| `machine:events` | `machine-events` (`MachineEvent`) | a lifecycle machine's event for a task or run; a producer's CloudEvent adds `source` and `data` (docs/sources.md) |
| `board:lanes` | `lane-events` (`LaneEvent`) | a task entering a Board lane, with its team, milestone and labels, and the actor, session and harness of a server write that moved it |
| `runs:events` | `run-events` (`RunEvent`) | a workflow run, or one of its steps, starting or ending; written through the CloudEvents ingest (docs/sources.md) |
| `runs:pipelines` | `pipeline-events` (`PipelineEvent`) | a CI pipeline's status or a workflow's state changing, as the Woodpecker runs adapter reads it (docs/sources.md) |
| `task:verdicts` | `verdict-events` (`VerdictEvent`) | a qa lens's `PASS` or `CHANGES` on a task in a round; written through the CloudEvents ingest (docs/sources.md) |
| `task:pruned` | `pruned-tasks` (`PrunedTasks`) | the ids of one batch of tasks the retention prune (docs/cli.md) deleted, committed with the deletion; a run writes one entry for each batch of up to 200, and none when it deletes no task |

A package test fails when a producer declares a stream that `EVENT_STREAMS` lacks, and when an entry a producer writes
does not validate against its stream's schema. An entry's `fields` are the record: `event_id` is the entry's
idempotency key and `at` is when the log took it. The records here are those of an instance's log.

The NATS bridge publishes a `board:lanes`, `machine:events` or `runs:pipelines` entry as a `bridge-messages` (`BridgeMessage`) body:
the entry's `event_id`, `stream`, `at` and its record as `fields`.

## References

A pull request, a commit, a session, a CI pipeline run and a test module are named by a typed reference: `change-ref`
(`ChangeRef`), `commit-ref` (`CommitRef`), `session-ref` (`SessionRef`), `pipeline-ref` (`PipelineRef`) and
`test-ref` (`TestRef`), each with its `kind`, the configured `adapter` instance and an opaque
`id` the core never parses (`change`, `github`, `trantor-org/trantor:10702`). Only the owning adapter turns a URL into a
reference or back: `GitHubAdapter.change_ref(url)` and `change_url(ref)`, which raise `ValueError` with the reason for a URL
from another forge or one that is not a pull request.

## The pattern

Declare a durable consumer on the stream, read the messages it holds, write each entry into your own store and ack the
message once the store has committed. A crash between the commit and the ack hands the message again, and the entry's
`event_id` as the sink's key keeps it from being copied twice, so a restart resumes where the sink stopped with no cursor
file of its own to lose.

The stream keeps a message only while a durable consumer filters its subject, so declare your consumer before the
entries you want are written: `nats consumer add starpulse-events-<board> my-sink --filter 'events.>' --pull
--ack explicit` (or the `nats.py` equivalent). A message is a JSON body with the entry's `id`, `stream`, `event_id`,
`at` and its record as `fields`.

```python
import json
import sqlite3

from starpulse.contracts import CONTRACTS, EVENT_STREAMS
from starpulse.event_log.stream import Inbox


def open_sink(path: str) -> sqlite3.Connection:
    sink = sqlite3.connect(path)
    sink.execute(
        "CREATE TABLE IF NOT EXISTS events ("
        "event_id TEXT PRIMARY KEY, stream TEXT NOT NULL, at REAL NOT NULL, record TEXT NOT NULL)"
    )
    return sink


def drain(inbox: Inbox, sink: sqlite3.Connection) -> int:
    """Copy the messages `inbox` holds into `sink`, acking each once it committed; return how many it read."""
    read = 0
    while (received := inbox.get(wait=False)) is not None:
        entry = json.loads(received.body)
        record = CONTRACTS[EVENT_STREAMS[entry["stream"]]].model_validate(entry["fields"])
        with sink:
            sink.execute(
                "INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?)",
                (entry["event_id"], entry["stream"], entry["at"], record.model_dump_json()),
            )
        received.ack()
        read += 1
    return read
```

`inbox` is a pull consumer's fetch: `JetStreamStream(url, "starpulse-events-<board>", ["events.>"]).subscribe("my-sink", ["events.>"])`
from `starpulse.bridge.durable` gives one that blocks for the next message when `get` is called with `wait=True`, which a
resident reader does in a loop.

- **Delivery is at least once.** A message the consumer did not ack within its `ack_wait` comes again, and one that
  arrived while the consumer was down waits for it. Key the sink on `event_id`, as above.
- **The stream holds no history.** A consumer sees the entries written after it was declared; the history is the
  history store's records, which the `starpulse` command line reads.
- **A record that fails validation** raises out of `drain` before anything commits and before the ack, so the sink never
  holds a record the contract rejects. Report it: the package's own producers write only valid records.

## Follow a subject

A consumer of the bridge's subjects, or of the events stream, calls `follow` instead of declaring its own consumer. It
passes the config file, a subject, a durable name and an async handler; StarPulse resolves the NATS address, the board
and the stream names, so renaming a stream breaks no consumer. The contract is the subject, without its
`starpulse.<board>.` prefix (`alert-notice.>`, `task.*.moved`), or a subject of the events stream (`events.task:moments`),
and the entry's `fields`.

```python
from starpulse.runtime.follow import Entry, Outcome, follow

async def handle(entries: list[Entry]) -> Outcome:
    save(entries)  # idempotent: a delivery can repeat
    return Outcome.DONE

await follow(config, "task.*.moved", "my-sink", handle, stop, deliver="new", batch=50)
```

- **StarPulse owns the loop and the ack.** It pulls, binds to the durable by name so a restart resumes from the last acked
  entry, and renews the ack deadline while a handler runs. `DONE` acks the batch, `RETRY` (or a raised exception) naks
  it after `retry_s`, and `DROP` terminates it. An entry whose body is not a record is dropped before the handler.
- **Set `ack_wait_s` and `max_deliver` on purpose.** An entry still unsettled after `max_deliver` deliveries (10 by
  default; `-1` for no limit) is dropped. `concurrency` batches of at most `batch` entries run at once, and bound the
  consumer's `MaxAckPending`.
- **A given-up event is recorded** by the bridge, for any durable consumer of the bridge's stream or the events stream:
  it counts `starpulse_bridge_given_up_total{stream,consumer}` on `/metrics` and logs the consumer, the stream and the
  stream sequence. It hears the server's max-deliveries advisory, which the server sends at the consumer's next pull
  after the last delivery failed. The advisory is not stored, so one sent while the bridge is down goes unrecorded.
  Nothing redelivers or copies the event, but giving up does not delete it: it can be read from its stream by that
  sequence until the stream's retention removes it.
- **`started`** runs once the durable exists, before the first fetch, for a catch-up pass whose events the durable then
  holds. `stop` (an `asyncio.Event`) ends the call after the batches in flight.
- **`bound`** is told, each time the durable is bound and before `started`, whether it has delivered nothing yet and how
  many seconds its stream keeps an entry. A catch-up pass can skip what the durable still holds: read only when the
  durable is new, or has been away longer than that.
- **A test** replaces `follow` with `starpulse.testing.follow.ScriptedFollow(entries)`, which delivers the scripted
  entries matching each subject and records the outcomes.
- A new durable starts at the whole history (`deliver="all"`) or only at what follows (`"new"`).

## Query the sink

Your store is plain SQL, so the dashboards it feeds are yours to shape. Here, how many tasks entered each lane:

```sql
SELECT json_extract(record, '$.lane') AS lane, COUNT(*) AS entries
FROM events
WHERE stream = 'board:lanes'
GROUP BY lane;
```
