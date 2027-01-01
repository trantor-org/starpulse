"""The Sessions write rules (`starpulse/sessions/write_rules`), run on the caller's connection."""

from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import Connection

def bind(connection: Connection, record: str) -> None:
    """Bind a session to its task, as the `BindSession` record the writer is sent says."""

def mark(connection: Connection, record: str) -> None:
    """Note a nudge or a released holder, as a `MarkSession` record says."""

def change(connection: Connection, record: str) -> str | None:
    """Note the model and effort a session is seen on, as a `ChangeProfile` record says; its task when its pair
    changed."""

def same_model(one: str, other: str) -> bool:
    """Whether two model ids name one model: a context-window suffix is no difference, and a family alias is the same
    model as a full id of that family."""

def add(connection: Connection, record: str) -> None:
    """Add the spend of an `AddSpend` record, however often: only the writer counts its `id` once."""

def stats(paths: Sequence[Path]) -> list[tuple[int, int] | None]:
    """The `(st_mtime_ns, st_size)` of each of `paths`, None for one that cannot be read, in one pass without the
    interpreter lock."""
