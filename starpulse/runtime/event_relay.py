"""Starts a worker's event relay: the worker publishes the events it appends to JetStream itself, right after each commit.
The drain publishes those the store's writer appends for it, on the relay's connection."""

from typing import Any

from starpulse.bridge.durable import events_stream, relay_stream
from starpulse.event_log import outbox
from starpulse.event_log.event_log import EventLog


def start(log: EventLog, config: Any) -> None:
    """The log's readers consume on `log.stream`; the relay publishes on a connection and loop of its own, so no publish waits behind a reader's pump or a lag read."""
    url = f"nats://127.0.0.1:{config.bridge.port}"
    # a log that was given a stream (a test's) keeps it, for the relay too
    if log.stream:
        outbox.relay(log, log.stream)
        return
    log.stream = events_stream(url, config.bridge.board)
    outbox.relay(log, relay_stream(url, config.bridge.board))
