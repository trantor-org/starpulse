"""One pooled store connection per thread for a pass of many small reads, shared by every reader of the store on that
thread that reads through `connected`: once as many threads as the pool has connections each hold one and wait for a
second, none is returned, and each waits out the pool's timeout and fails."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine

_pins = threading.local()


def _held() -> dict[Engine, Connection]:
    if (held := getattr(_pins, "held", None)) is None:
        held = _pins.held = {}
    return held


@contextmanager
def pin(engine: Engine) -> Iterator[None]:
    """Within the block each `connected` read of `engine` on this thread shares one pooled connection, so the pass checks
    out once and none of those reads waits on the pool while the pass holds a connection; a write still takes its own. Each read still sees the database as it stands, as
    a statement of its own does; the block is re-entrant."""
    held = _held()
    if engine in held:
        yield
        return
    with engine.connect() as db:
        held[engine] = db
        try:
            yield
        finally:
            del held[engine]


@contextmanager
def connected(engine: Engine) -> Iterator[Connection]:
    """A connection to read `engine` with: this thread's `pin` while it holds one, else one of its own."""
    if (held := _held().get(engine)) is not None:
        yield held
        return
    with engine.connect() as db:
        yield db
