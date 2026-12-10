"""Starts a worker's event relay: the worker publishes the events it appends to JetStream itself, right after each commit."""

from typing import Any

from starpulse.bridge.durable import events_stream
from starpulse.event_log import outbox
from starpulse.event_log.event_log import EventLog


def start(log: EventLog, config: Any) -> None:
    """The same stream is where the log's readers consume."""
    stream = events_stream(f"nats://127.0.0.1:{config.bridge.port}", config.bridge.board)
    log.stream = log.stream or stream  # a log that was given one (a test's) keeps it
    outbox.relay(log, stream)
