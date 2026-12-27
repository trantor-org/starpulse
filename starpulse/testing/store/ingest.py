"""The server's CloudEvents ingest applied to a scratch event log, and a pipeline change the runs adapter logs, for a test of a producer or consumer."""

import threading
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from starpulse.bridge.following import ingest
from starpulse.event_log.event_log import Entry, EventLog
from starpulse.event_log.wake import StopEvent
from starpulse.machine_engine import describe, load_machine
from starpulse.runs.adapters.inbound.cloudevents import CloudEventsIngest
from starpulse.runs.adapters.inbound.ingest import tokens
from starpulse.runs.adapters.outbound import woodpecker
from starpulse.runs.model.config import Producer
from starpulse.runs.model.run_events import PIPELINES
from starpulse.testing.bridge.memory_stream import appended

__all__ = ["applying", "pipeline_change"]


@contextmanager
def applying(
    nats: str,
    board: str,
    log: EventLog,
    *,
    source: str,
    token_env: str,
    token: str,
    machines: Mapping[str, Path],
    actors: Sequence[str],
) -> Generator[None]:
    """Apply the events the ingest stream of `board` on the NATS server at `nats` holds to `log`, until the block ends.

    The one producer is `source`, which `token` (read from the environment variable `token_env`) speaks for. It may send the
    events of `machines` (each a name and the YAML file declaring it) as one of `actors`.
    """
    producers = (Producer(source, token_env, machines=tuple(machines), actors=tuple(actors)),)
    events = CloudEventsIngest(
        {p.name: p for p in producers},
        tokens(producers, {token_env: token}),
        log,
        {name: describe(load_machine(path).machine) for name, path in machines.items()},
    )
    stop = StopEvent()
    threading.Thread(target=ingest.apply, args=(nats, board, events, stop), daemon=True).start()
    try:
        yield
    finally:
        stop.set()


def pipeline_change(log: EventLog, repository: str, pipeline: Mapping[str, Any]) -> Entry:
    """Log the Woodpecker `pipeline` of `repository` through the runs adapter as it observes one, and return the entry it appended."""
    seen = max((entry.id for entry in appended(log, PIPELINES)), default=0)
    woodpecker.Stream(f"http://ci.invalid/{repository}", log, lambda: None).handle(repository, dict(pipeline))
    (entry,) = (entry for entry in appended(log, PIPELINES) if entry.id > seen)
    return entry
