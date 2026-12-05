"""The event store: one append-only stream per subject, appended by compare-and-swap on the stream head."""

from starpulse.event_log.store.event_store import (
    CannotUpcast,
    LegacyStream,
    EventStore,
    InvalidPayload,
    NewEvent,
    StaleVersion,
    StoredEvent,
    Upcasters,
    keyed_sql,
    stream_keyed,
    stream_of,
    streams_keyed,
)
from starpulse.event_log.store.tables import NEWEST_EVENT, metadata

__all__ = [
    "CannotUpcast",
    "LegacyStream",
    "NEWEST_EVENT",
    "metadata",
    "EventStore",
    "keyed_sql",
    "InvalidPayload",
    "NewEvent",
    "StaleVersion",
    "StoredEvent",
    "Upcasters",
    "stream_keyed",
    "streams_keyed",
    "stream_of",
]
