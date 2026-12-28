"""What a task write reads of the machines and the policies, held until one of them changes.

A machine's state table and the policies' on-flag were queried and parsed on every write, though a machine or a policy
changes only on its own write. A log's engine holds each such read with the value of its signal (the statement the commit
watch reads, `EventLog.signal_version`) at the time it was read, and a read held at an older value is read again. A write
in this process forgets what it changes at once; one in another process is seen once the commit watch has woken, as
`policy_registry.kept` sees a policy write. Nothing is held on an engine with no log, nor on a file store whose log runs no
commit watch (a process with no follower, such as a seeder, starts none here: its open connection would block a journal
mode change). A store in memory, which no other process writes, holds only what this process's writes forget.
"""

import threading
import weakref
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, Engine

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import EventLog

__all__ = ["DIRTY", "attach", "drop", "forget", "held"]

#: Set in a connection's info while it holds an uncommitted write of a machine or policy, which a rollback would undo: a
#: read on it is neither held nor taken from what is held. The log clears it when the connection returns to the pool.
DIRTY = "held.dirty"

_LOGS: weakref.WeakKeyDictionary[Engine, weakref.ref[EventLog]] = (
    weakref.WeakKeyDictionary()
)  # the log holds its engine
_KEPT: weakref.WeakKeyDictionary[Engine, dict[Any, tuple[int, Any]]] = weakref.WeakKeyDictionary()
_LOCK = threading.Lock()


def attach(engine: Engine, log: EventLog) -> None:
    """Hold reads on `engine` against `log`'s commit watch."""
    with _LOCK:
        _LOGS[engine] = weakref.ref(log)


def drop(engine: Engine) -> None:
    """Drop what is held on `engine`."""
    with _LOCK:
        _KEPT.pop(engine, None)


def forget(db: Connection) -> None:
    """Drop what is held on `db`'s engine, before a write of a machine or policy in `db`'s transaction. A read on
    another connection meanwhile may hold the old value again, so the log drops it once more when `db` returns to the
    pool, after the commit (`EventLog._released`)."""
    db.info[DIRTY] = True
    drop(db.engine)


def held[T](db: Connection, key: Any, signal: str, load: Callable[[], T]) -> T:
    """What `load` reads for `key`, again only after `signal`'s value moved or a write in this process forgot it."""
    ref = _LOGS.get(db.engine)
    log = ref() if ref else None
    if log is None or db.info.get(DIRTY) or (log.file and not log.watching):
        return load()
    version = log.signal_version(signal, db) if log.file else 0  # before the read, so a commit during it reads again
    with _LOCK:
        found = _KEPT.get(db.engine, {}).get(key)
    if found is not None and found[0] == version:
        return found[1]
    value = load()
    with _LOCK:
        _KEPT.setdefault(db.engine, {})[key] = (version, value)
    return value
