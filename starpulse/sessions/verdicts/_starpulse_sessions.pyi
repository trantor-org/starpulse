"""The Sessions write rules (`starpulse/sessions/write_rules`), run on the caller's connection."""

from sqlalchemy import Connection

def bind(connection: Connection, record: str) -> None:
    """Bind a session to its task, as the `BindSession` record the writer is sent says."""

def mark(connection: Connection, record: str) -> None:
    """Note a nudge or a released holder, as a `MarkSession` record says."""

def add(connection: Connection, record: str) -> None:
    """Add the spend of an `AddSpend` record, however often: only the writer counts its `id` once."""
