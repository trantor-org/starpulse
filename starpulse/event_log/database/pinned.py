"""One pooled store connection per thread for a pass of many small reads, shared by every reader of the store on that
thread that reads through `connected`: once as many threads as the pool has connections each hold one and wait for a
second, none is returned, and each waits out the pool's timeout and fails. A thread's open `writing` is shared the same
way, so a read inside a write sees what the write has written."""

import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine

_pins = threading.local()


def _held() -> dict[Engine, Connection]:
    if (held := getattr(_pins, "held", None)) is None:
        held = _pins.held = {}
    return held


def _writes() -> dict[Engine, Connection]:
    if (writes := getattr(_pins, "writes", None)) is None:
        writes = _pins.writes = {}
    return writes


def _after() -> list[Callable[[], None]]:
    if (after := getattr(_pins, "after", None)) is None:
        after = _pins.after = []
    return after


@contextmanager
def writing(engine: Engine) -> Generator[Connection]:
    """A write of `engine` under its write lock: inside this thread's open write, a savepoint of it, whose raise rolls
    back the block's writes alone; else a transaction of its own, begun with `BEGIN IMMEDIATE` and committed as the
    block ends, which every `connected` read and `writing` of `engine` on this thread joins until then."""
    writes = _writes()
    if (open_write := writes.get(engine)) is not None:
        with open_write.begin_nested():
            yield open_write
        return
    try:
        with engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            writes[engine] = db
            try:
                yield db
            finally:
                del writes[engine]
    except BaseException:
        if not writes:
            _after().clear()
        raise
    if not writes:
        done, _pins.after = _after(), []
        for work in done:
            work()


def after_write(work: Callable[[], None]) -> None:
    """Run `work` once this thread's open `writing` commits, or now when none is open; the open write rolled back whole drops it."""
    if _writes():
        _after().append(work)
    else:
        work()


@contextmanager
def pin(engine: Engine) -> Generator[None]:
    """Within the block each `connected` read of `engine` on this thread shares one pooled connection, so the pass checks
    out once and none of those reads waits on the pool while the pass holds a connection; a write still takes its own. Each read still sees the database as it stands, as
    a statement of its own does; the block is re-entrant."""
    held = _held()
    if engine in held or engine in _writes():
        yield
        return
    with engine.connect() as db:
        held[engine] = db
        try:
            yield
        finally:
            del held[engine]


@contextmanager
def connected(engine: Engine) -> Generator[Connection]:
    """A connection to read `engine` with: this thread's open `writing` or `pin` while it holds one, else one of its own."""
    if (held := _writes().get(engine) or _held().get(engine)) is not None:
        yield held
        return
    with engine.connect() as db:
        yield db
