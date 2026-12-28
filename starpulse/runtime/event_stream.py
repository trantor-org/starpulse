"""Attaches the events stream a worker's readers consume to its log."""

from typing import Any

from starpulse.bridge.following.durable import events_stream
from starpulse.event_log.log.event_log import EventLog


def attach(log: EventLog, config: Any) -> None:
    """Give `log` the `[bridge]` server's events stream; a log that was given a stream (a test's) keeps it."""
    if not log.stream:
        log.stream = events_stream(f"nats://127.0.0.1:{config.bridge.port}", config.bridge.board)
