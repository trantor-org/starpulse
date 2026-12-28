"""The Sessions write rules (`starpulse/sessions/write_rules`), run on the caller's connection."""

from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import Connection

def bind(connection: Connection, record: str) -> None:
    """Bind a session to its task, as the `BindSession` record the writer is sent says."""

def mark(connection: Connection, record: str) -> None:
    """Note a nudge or a released holder, as a `MarkSession` record says."""

def add(connection: Connection, record: str) -> None:
    """Add the spend of an `AddSpend` record, however often: only the writer counts its `id` once."""

def stats(paths: Sequence[Path]) -> list[tuple[int, int] | None]:
    """The `(st_mtime_ns, st_size)` of each of `paths`, None for one that cannot be read, in one pass without the
    interpreter lock."""
