"""StarPulse's event log: the events stream readers consume, fed by an outbox table in the history store that producers write.

Every producer on the host appends one outbox row (`EventLog.publish`), which never raises, so reporting an event never
fails the work that caused it; it waits out a locked store, so contention delays an event and never drops it. The row
is written in the transaction of the state change, and `outbox.follow` publishes it to the events stream and deletes
it once the stream acked it, so the store keeps only what is in flight. A reader is a consumer of that stream
(`EventLog.read`, `event_log.reader`).

The database is the history store's: SQLite by default (in WAL mode, so processes on the host append while the
server reads) or the file a `database_url` names. Delivery is at-least-once, so a handler
treats `event_id` as its idempotency key.

A follower of the store's state sleeps until something wakes it, never on a timer. An append in this process wakes every waiting follower at once,
and on SQLite so does a commit by another process: one watcher thread per log blocks on a file watch of the store
(`event_log.watch`: inotify or kqueue) and rereads `PRAGMA data_version` when the watch fires. A `StopEvent` ends the
wait too (`EventLog.wait_for_append`). A platform with no file watch falls back to waking every `FALLBACK_WAKE_S`, an
hour, and logs once that it has none.

`data_version` moves on every commit, a follower's own checkpoint write included, so `run_on_wake` takes a `signal`: a
statement for what its step reads, which the watcher reads after each commit and shares among the followers of one
statement. The follower wakes only when that value moves. A follower of a table no event announces names that table, so
a missing wake stalls the follower, never the commit. `keep_wakes` counts each follower's wakes for the Page API's
`/metrics` (`follower_wakes`).
"""

import functools
import logging
import os
import selectors
import sqlite3
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast
from urllib.parse import quote

from sqlalchemy import (
    ColumnElement,
    Engine,
    Update,
    bindparam,
    create_engine,
    event,
    literal_column,
    select,
    text,
    update,
)
from sqlalchemy.dialects import sqlite
from sqlalchemy.engine import Connection, ExceptionContext, make_url
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.pool import NullPool

from starpulse.contracts.adapters import TaskKeys
from starpulse.contracts.harness import Harness
from starpulse.contracts.settings import HarnessConfig, SchedulerSettings, UiPreferences
from starpulse.event_log import held as held_reads
from starpulse.event_log.follower_wakes import WAKES
from starpulse.event_log.lock_holders import log_holders_on_lock
from starpulse.event_log.migrate import require_migrated
from starpulse.event_log.signals import Signals, read_value
from starpulse.event_log.store_commits import COMMITS
from starpulse.event_log.stream import Stream
from starpulse.event_log.tables import (
    epoch,
    event_outbox,
    harness_config,
    machine_events,
    ui_preferences,
)
from starpulse.event_log.wake import FALLBACK_WAKE_S, RETRY_DELAY, StopEvent
from starpulse.event_log.watch import open_watch
from starpulse.event_log.write_timing import TimedConnection
from starpulse.event_log.writer import client as writer_client
from starpulse.event_log.writer.writes import (
    AppendEvent,
    PatchHarnessConfig,
    PatchUiPreferences,
    PutHarnessConfig,
    PutSchedulerSettings,
    PutUiPreferences,
    SetHarness,
    SetLimits,
    SetQuietHours,
    SetSessionCap,
    scheduler_row,
)

if TYPE_CHECKING:  # annotation only: the reader imports this module
    from starpulse.event_log.reader import Reader

__all__ = ["Entry", "EventLog", "WAL_SIZE_LIMIT", "bound_wal", "read_only_engine", "store_engine"]

logger = logging.getLogger(__name__)

#: Set once the process has logged that it has no file watch, so the line appears once however many logs it opens.
_NO_WATCH_LOGGED = threading.Event()

#: The `slot` of the one row `scheduler_settings` and `ui_preferences` hold.
_ONE_ROW = 1

#: How long SQLite waits on another process's write lock before a write gives up, in seconds; `publish` then tries again. It
#: outlasts the multi-second disk stalls of the host's weekly snapshot backup, which held writes past a 5 s wait.
_SQLITE_BUSY_TIMEOUT = 30.0

#: The most the -wal file keeps after a checkpoint resets it. SQLite keeps the file at its high-water mark otherwise,
#: so one burst left a 462 MB file holding a few hundred frames. Only the connection whose commit restarts the log
#: truncates it, so every connection to the database sets this, not the history store's alone: an unbounded writer
#: restarting the log left a 4.4 GB file holding 1.5 GB of frames (21.6 GB at its worst, 2026-11-18).
WAL_SIZE_LIMIT = 64 * 1024 * 1024

#: How long a checkpoint that truncates an oversized -wal file waits on readers and the write lock, in milliseconds. It
#: holds every writer off while it waits, so it gives up long before an append's own `_SQLITE_BUSY_TIMEOUT`.
_WAL_TRUNCATE_WAIT_MS = 1000

#: How long, in seconds, a truncate that found a reader still on the log leaves the next one.
_WAL_TRUNCATE_RETRY_S = 5.0

#: A run of failed truncates logs its first try and every this many after (5 min at `_WAL_TRUNCATE_RETRY_S`).
_WAL_FAILURE_LOG_EVERY = 60

#: A -wal past this many bytes (SQLite's default 1000-page autocheckpoint at 4 KiB pages) gets a PASSIVE checkpoint
#: from the `wal-truncate` thread, so no request's COMMIT runs it.
_WAL_CHECKPOINT_BYTES = 4 * 1024 * 1024

#: The -shm byte offsets SQLite locks for WAL read marks 1-4 (`WAL_READ_LOCK(1)` to `(4)`); mark 0 reads the database
#: file alone and never holds the log.
_WAL_READ_MARK_LOCKS = (124, 127)

#: How many times the log tries to switch its SQLite database to WAL, which fails at once, without waiting on the busy
#: timeout, while another connection opens or closes the database.
_PRAGMA_ATTEMPTS = 20

#: How many idle connections a file database's pool keeps, and how many a burst past it may open (closed again as they
#: come back), for a process with no role: the 2026-11-09 profile found a pool smaller than the burst of tail and
#: worker state follower threads costing 8-10 % of the contexts worker's CPU in closes and reopens.
_POOL_SIZE = 64
_POOL_OVERFLOW = 16

#: Pool size and overflow per worker role, from the peak open store connections of each child over two live units
#: (sampled by fd count; the pool never shrinks below its peak): api 44, contexts 24, pulls 16, github 8. Each size
#: covers its peak and each size plus overflow stays below the 80 of `_POOL_SIZE` and `_POOL_OVERFLOW`, so a laptop's
#: idle connections hold what a child uses, not 64 apiece.
POOL_BY_ROLE: dict[str, tuple[int, int]] = {
    "api": (48, 16),
    "contexts": (32, 16),
    "pulls": (20, 8),
    "github": (10, 8),
}
_pool_role: str | None = None


def pool_role() -> str:
    """The worker role this process runs as (`use_pool_role`), `contexts` when none was set."""
    return _pool_role or "contexts"


def _writing_process() -> str:
    """The name this process's writes are timed under: its worker role, `other` for a process with none."""
    return _pool_role or "other"


_TIMED = functools.partial(TimedConnection, process=_writing_process)


def use_pool_role(role: str) -> None:
    """Size the pools `store_engine` builds from here on for the worker `role`; a role with no entry keeps the default."""
    global _pool_role
    _pool_role = role


#: A write of no row: it takes the write lock and leaves the -wal file and `data_version` as they were.
_AWAIT_COMMIT = f'DELETE FROM "{event_outbox.name}" WHERE 0'


#: The `Entry.id` of an outbox row `queue_event` has queued: no cursor is past 0.
QUEUED = 0


class Entry(NamedTuple):
    """One row of the log: `id` is the cursor to resume after, `QUEUED` for an outbox row its commit has yet to insert."""

    id: int
    stream: str
    event_id: str
    fields: dict[str, Any]
    at: float


def _watch_commits(
    log: weakref.ref[EventLog], database: str, fallback: float, baseline: threading.Event, ended: int
) -> None:
    """Wake waiters whenever another connection commits to `database`, setting `baseline` after the first read.
    The thread blocks on a file watch of the store (and on `ended`, the read end of the pipe the log's finalizer
    closes), then rereads `PRAGMA data_version`, which changes only for commits made through other connections. The
    connection holds no transaction, so it never stalls a checkpoint. Without a file watch, or after a failed read, it
    waits `fallback` seconds instead and says once that it has no watch.

    The thread holds the log only through `log`: a log its owner drops closes the pipe and ends this thread at once;
    a bound method as the target would keep the log alive for the life of the process."""
    watch = open_watch(database)
    selector = selectors.DefaultSelector()
    selector.register(ended, selectors.EVENT_READ)
    if watch is None:
        if not _NO_WATCH_LOGGED.is_set():
            _NO_WATCH_LOGGED.set()
            logger.warning(
                "EventLog: no file watch on this platform; waking on commits by other processes every %ss", fallback
            )
    else:
        selector.register(watch.fileno(), selectors.EVENT_READ)
    version = None
    connection = None
    healthy = True
    woken = False
    while (owner := log()) is not None:
        try:
            if connection is None:
                connection = sqlite3.connect(database, timeout=_SQLITE_BUSY_TIMEOUT, isolation_level=None)
            if woken or not healthy:
                # The watch fires on the write to the `-wal` file, before the writer publishes the commit in the shared
                # index (a memory-mapped write the watch cannot see): taking the write lock waits for that commit to end.
                # A baseline read after a failed check waits too, or it predates a commit the watch already announced.
                _await_commit(connection)
            current = connection.execute("PRAGMA data_version").fetchone()[0]
            # after a failed check a commit may have landed before this baseline read: wake the readers once
            if (not healthy or version is None or current != version) and (signals := owner._signals) is not None:
                signals.probe(connection)
            if not healthy or (version is not None and current != version):
                owner._wake()
            version, healthy = current, True
        except sqlite3.Error as exc:  # the file is locked or gone: wake the readers to look, and look again later
            logger.debug("EventLog: data_version check failed: %s", exc)
            if healthy:
                if (signals := owner._signals) is not None:
                    signals.reset()
                owner._wake()
            connection, version, healthy = None, None, False
        del owner
        baseline.set()
        blocked = selector.select(None if watch is not None and healthy else fallback)
        if any(key.fd == ended for key, _ in blocked):
            break
        woken = watch is not None
        if watch is not None:
            watch.drain()
    if connection is not None:
        connection.close()
    selector.close()
    os.close(ended)
    if watch is not None:
        watch.close()


def _await_commit(connection: sqlite3.Connection) -> None:
    """Take and drop the store's write lock, in one statement: SQLite holds it only inside the call, where the GIL is
    released, so no other thread's Python runs while every writer waits. A store without the table yet takes two."""
    try:
        connection.execute(_AWAIT_COMMIT)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("ROLLBACK")


def _sqlite_wal(dbapi_connection: Any) -> None:
    """Switch the database to WAL. The mode is kept in the database file, so the log does it once, not per connection."""
    cursor = dbapi_connection.cursor()
    for attempt in range(_PRAGMA_ATTEMPTS):
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            break
        except sqlite3.OperationalError:
            if attempt == _PRAGMA_ATTEMPTS - 1:
                raise
            # adr-exempt: handshake
            time.sleep(0.05)
    cursor.close()


def _sqlite_pragmas(dbapi_connection: Any, _record: Any) -> None:
    """The pragmas each connection keeps for itself: the database file keeps none of `synchronous`, the WAL limit and `foreign_keys`."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute(f"PRAGMA journal_size_limit={WAL_SIZE_LIMIT}")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def bound_wal(engine: Engine, stop: threading.Event, *writers: Engine) -> None:
    """Start the thread that truncates the engine's database's -wal file whenever it is past `WAL_SIZE_LIMIT`, until
    `stop` is set. One process runs it (the api worker's); a connection checkin runs no checkpoint.

    `journal_size_limit` shrinks the file only when a commit restarts the log, and SQLite restarts it only at a moment
    no reader is on any of its frames. Readers that always overlap (the contexts worker's) leave no such
    moment, so the file grows without bound while every checkpoint backfills it. A `TRUNCATE` checkpoint holds writers off
    until the readers on old frames end, and readers that begin meanwhile read the backfilled database file, so it
    ends the overlap; it gives up after `_WAL_TRUNCATE_WAIT_MS` and is not tried again for `_WAL_TRUNCATE_RETRY_S`.

    A try that leaves the file oversized is logged as a warning on the first try and every `_WAL_FAILURE_LOG_EVERY`
    tries after, naming the frames it could not backfill and the processes reading the log; the try that ends the run
    of failures logs how many there were.

    Below the bound the thread runs the PASSIVE checkpoint SQLite would otherwise run in the COMMIT that crosses its
    1000-page autocheckpoint, and the connections of `engine` and of `writers` (the process's other engines on the
    database) turn that autocheckpoint off, so no request waits on it.
    """
    database = engine.url.database
    if database in (None, "", ":memory:"):
        return
    wal = Path(f"{database}-wal")
    unpooled = unpooled_engine(engine)
    for writer in (engine, *writers):
        event.listen(writer, "connect", _no_autocheckpoint)
        writer.dispose()  # the connections pooled before keep their autocheckpoint

    def checkpoint() -> str | None:
        try:
            size = wal.stat().st_size
            if size <= min(_WAL_CHECKPOINT_BYTES, WAL_SIZE_LIMIT):
                return None
            with unpooled.connect() as db:
                if size <= WAL_SIZE_LIMIT:
                    db.exec_driver_sql("PRAGMA wal_checkpoint(PASSIVE)")
                    return None
                raw = db.connection.dbapi_connection
                raw.execute(f"PRAGMA busy_timeout={_WAL_TRUNCATE_WAIT_MS}")
                busy, frames, backfilled = raw.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except FileNotFoundError:  # no -wal file yet
            return None
        except (OSError, SQLAlchemyError, sqlite3.Error) as exc:
            return str(exc)
        return f"busy={busy}, {backfilled} of {frames} frames backfilled" if busy else None

    def truncate() -> None:
        failures = 0
        while not stop.wait(_WAL_TRUNCATE_RETRY_S):
            if (failure := checkpoint()) is None:
                if failures:
                    logger.info("wal-truncate: the -wal is back under its bound after %d failed tries", failures)
                failures = 0
                continue
            if failures % _WAL_FAILURE_LOG_EVERY == 0:
                logger.warning(
                    "wal-truncate: the %s-byte -wal stays past its bound (try %d: %s); log readers: %s",
                    _size_or_none(wal),
                    failures + 1,
                    failure,
                    ", ".join(_wal_readers(database)) or "none seen",
                )
            failures += 1

    threading.Thread(target=truncate, name="wal-truncate", daemon=True).start()


def _no_autocheckpoint(dbapi_connection: Any, _record: Any) -> None:
    dbapi_connection.execute("PRAGMA wal_autocheckpoint=0")


def _size_or_none(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


def _wal_readers(database: str) -> list[str]:
    """Each process holding a WAL read mark on `database` (SQLite's read-lock bytes 1-4 of the -shm file, from
    /proc/locks), as `pid N (command)`; empty where /proc/locks is absent."""
    try:
        info = os.stat(f"{database}-shm")
        with open("/proc/locks") as locks:
            lines = locks.read().splitlines()
    except OSError:
        return []
    key = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    pids = set()
    for line in lines:
        fields = line.split()
        if "->" in fields or len(fields) < 8 or fields[5] != key:  # a waiter, not a holder
            continue
        start, end = int(fields[6]), fields[7]
        if start <= _WAL_READ_MARK_LOCKS[-1] and (end == "EOF" or int(end) >= _WAL_READ_MARK_LOCKS[0]):
            pids.add(int(fields[4]))
    return [f"pid {pid} ({_command(pid)})" for pid in sorted(pids)]


def _command(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()[:120]
    except OSError:
        return "gone"


#: What an entry also writes in the transaction that appends it, given `(db, event_id, fields)`.
Writer = Callable[[Connection, str, Mapping[str, Any]], None]


class Sent(NamedTuple):
    """What a process tells the store's writer beside an event it sends, and `after(new)`, run once the writer answers
    that it committed, `new` when that write queued the event."""

    keys: TaskKeys | None = None
    edge: tuple[str, str] | None = None
    after: Callable[[bool], None] = lambda new: None


class Followed(NamedTuple):
    """An in-append writer that also names this process's share of an append the store's writer makes."""

    write: Callable[..., None]
    sent: Callable[[Mapping[str, Any]], Sent]

    def __call__(self, db: Connection, event_id: str, fields: Mapping[str, Any]) -> None:
        self.write(db, event_id, fields)


#: Each such stream's writer, built once; process-wide, so every `EventLog` of the process writes it.
IN_APPEND: dict[str, Callable[[], Writer]] = {}


def write_in_append(stream: str, build: Callable[[], Writer]) -> None:
    """Have every entry this process appends to `stream` also run the writer `build` returns, in the append's
    transaction; where the store's writer makes the append, the writer keeps those rows and the built writer's
    `sent(fields)`, a `Sent`, names this process's share (`Followed`). One without it keeps its appends in this process. `build` runs at the first such append (or at `warm_in_append`), before its transaction, and again after it raised."""
    IN_APPEND[stream] = functools.cache(build)


def warm_in_append() -> None:
    """Build every `write_in_append` writer now, so no append pays for it: a process that takes requests calls this once
    its store is open. A writer that cannot be built is logged and built again by the first append, as without this."""
    for stream, build in IN_APPEND.items():
        try:
            build()
        except Exception:
            logger.warning("EventLog: the writer of %s was not built ahead of its first append", stream, exc_info=True)


def _savepoint(db: Connection, key: str, write: Callable[..., None], *args: Any) -> None:
    """Run `write(*args)` in `db`'s transaction; when it raises, roll back its writes alone and log, unless SQLite rolled
    back the whole transaction, which raises."""
    try:
        with db.begin_nested():
            write(*args)
    except Exception:
        dbapi = cast("sqlite3.Connection", db.connection.dbapi_connection)
        if not dbapi.in_transaction:  # the append went too
            raise
        logger.warning("EventLog: what follows %s was not written", key, exc_info=True)


class EventLog:
    """The log in one database. Opening it is lazy and retried, so a producer that starts before its database is
    reachable appends once it is."""

    def __init__(self, url: str, *, engine: Engine | None = None, fallback_interval: float = FALLBACK_WAKE_S) -> None:
        self.url = url
        self._fallback_interval = fallback_interval
        self._engine = engine
        self._ready = False
        self._lock = threading.Lock()
        self._appended = threading.Condition()
        self._appends = 0
        self._signals: Signals | None = None  # built by the first follower of a signal (`_signal_watch`)
        #: Called with the outbox rows a connection of this log's engine committed (`outbox.relay` sets it).
        self.relay: Callable[[list[Entry]], None] | None = None
        #: The name the outbox rows of this log's engine carry while its relay lives (`outbox.relay` sets it).
        self.claim: str | None = None
        #: The stream that relay publishes on, a connection no reader pumps.
        self.relayed_on: Stream | None = None
        self._wakes_child: str | None = None
        self._watching = False
        self._unwatch: Callable[[], object] | None = None
        self._held = threading.local()  # `holding`'s reads, per thread
        #: The stream the readers consume, attached by the process that runs them; None where nothing reads.
        self.stream: Stream | None = None

    def close(self) -> None:
        """Release the database connections the log holds and end its commit watch; the log reopens, and watches
        again, on its next use."""
        with self._lock:
            if self._engine is not None:
                self._engine.dispose()
            if self._unwatch is not None:
                self._unwatch()
                self._unwatch, self._watching = None, False

    @property
    def engine(self) -> Engine:
        """The engine with the log's tables created; raises while the database cannot be opened."""
        with self._lock:
            if not self._ready:
                if self._engine is None:
                    self._engine = store_engine(self.url)
                with self._engine.connect() as db:
                    _sqlite_wal(db.connection.dbapi_connection)
                require_migrated(self._engine)
                held_reads.attach(self._engine, self)
                event.listen(self._engine, "checkout", self._taken)
                event.listen(self._engine, "checkin", self._released)
                self._ready = True
            assert self._engine is not None
            return self._engine

    def _taken(self, _dbapi: object, record: Any, _proxy: object) -> None:
        record.info[_CLAIM_INFO] = self.claim

    def _released(self, _dbapi: object, record: Any) -> None:
        """Hand the relay the outbox rows a connection wrote once it is back in the pool, so after its commit (the engine's
        `commit` event fires before it). A rolled-back row is no longer among them (`_forget_unstamped`, `_rewind_savepoint`)."""
        record.info.pop(_SAVEPOINTS_INFO, None)
        if record.info.pop(held_reads.DIRTY, None) and self._engine is not None:
            held_reads.drop(self._engine)
        if (rows := record.info.pop(_OUTBOX_INFO, None)) and self.relay is not None:
            self.relay(rows)

    @contextmanager
    def holding(self, *, preferences: bool = False) -> Iterator[None]:
        """Within the block, answer `scheduler_settings` (and with `preferences`, `ui_preferences`) on this thread from
        one read, so a caller of many small reads takes one connection instead of one each: under load each connection
        and statement waits its turn for the GIL. A failed read holds nothing, so each read goes to the store and fails
        as it would have; a write in the block is not seen by its reads. A block inside one that holds what it asks
        reads nothing more."""
        before = (getattr(self._held, "reads", None), getattr(self._held, "preferences", None))
        if before[0] is not None and (before[1] is not None or not preferences):
            yield
            return
        try:
            with self.engine.connect() as db:
                self._held.reads = scheduler_row(db)
                self._held.preferences = _preferences_row(db) if preferences else None
        except Exception:
            logger.warning("event log: the held read failed; each read goes to the store", exc_info=True)
        try:
            yield
        finally:
            self._held.reads, self._held.preferences = before

    def scheduler_settings(self) -> SchedulerSettings:
        """What an operator set on the scheduler, the defaults while none is. Raises on a database error, so a caller
        that must fail closed decides what an unreadable setting means."""
        held = getattr(self._held, "reads", None)
        if held is not None:
            return held
        with self.engine.connect() as db:
            return scheduler_row(db)

    def put_scheduler_settings(self, **changes: Any) -> None:
        """Keep each of `changes`, a field of `SchedulerSettings`, leaving the others as they are. Raises a `ValueError`
        for a value the model refuses, changing nothing, and on a database error."""
        writer_client.write(self.engine, PutSchedulerSettings(changes=changes))

    # Each setter below is a named write the writer judges; `direct` judges it with the Python rules where this process
    # writes the store itself, and answers the fields to keep. A refusal raises a `ValueError` either way.

    def set_quiet_hours(self, window: object, direct: Callable[[], Mapping[str, Any]]) -> None:
        writer_client.write(self.engine, SetQuietHours(window=window), _scheduler(direct))

    def set_harness(
        self, harness: object, declared: dict[str, Any] | None, direct: Callable[[], Mapping[str, Any]]
    ) -> None:
        writer_client.write(self.engine, SetHarness(harness=harness, declared=declared), _scheduler(direct))

    def set_session_cap(self, harness: Harness, cap: object, direct: Callable[[], Mapping[str, Any]]) -> None:
        writer_client.write(self.engine, SetSessionCap(harness=harness, cap=cap), _scheduler(direct))

    def set_limits(self, limits: Mapping[str, object], direct: Callable[[], Mapping[str, Any]]) -> None:
        writer_client.write(self.engine, SetLimits(limits=dict(limits)), _scheduler(direct))

    def ui_preferences(self) -> UiPreferences:
        """How every device draws the page, the defaults while none is chosen. Raises on a database error."""
        if (held := getattr(self._held, "preferences", None)) is not None:
            return held
        with self.engine.connect() as db:
            return _preferences_row(db)

    def patch_ui_preferences(
        self, patch: Mapping[str, Any], direct: Callable[[], UiPreferences], *, judge_only: bool = False
    ) -> None:
        """Keep `patch`'s fields over the row, or with `judge_only` keep nothing; `direct` answers the row they leave."""

        def here() -> PutUiPreferences | None:
            preferences = direct()
            return None if judge_only else PutUiPreferences(preferences=preferences)

        writer_client.write(self.engine, PatchUiPreferences(patch=dict(patch), judge_only=judge_only), here)

    def harness_config(self) -> list[HarnessConfig]:
        """The harness config an operator kept, one row per harness, none while the declared config holds. Raises on a
        database error."""
        with self.engine.connect() as db:
            columns = [harness_config.c[name] for name in HarnessConfig.model_fields]
            rows = db.execute(select(*columns).order_by(text("rowid"))).mappings().all()
        return [HarnessConfig.model_validate(dict(row)) for row in rows]

    def patch_harness_config(self, direct: Callable[[], list[HarnessConfig]], **patch: Any) -> None:
        """Keep the config in force as `patch`, a `PatchHarnessConfig`, changes it; `direct` answers the rows it leaves."""
        writer_client.write(self.engine, PatchHarnessConfig(**patch), lambda: PutHarnessConfig(rows=direct()))

    def _sent_to_writer(self, stream: str, fields: Mapping[str, Any], key: str) -> tuple[int | None] | None:
        """The cursor of the append the store's writer made, in a tuple; None when this process makes it itself."""
        if not writer_client.routes(self.engine.url.database) or (sent := self.told(stream, fields, key)) is None:
            return None
        change = AppendEvent.of(stream, key, dict(fields), sent.keys, sent.edge)
        if (answer := writer_client.send(self.engine.url.database, change)) is None:
            return None
        cursor, new = answer
        self.followed(sent, new, key)
        return (cursor,)

    def told(self, stream: str, fields: Mapping[str, Any], key: str) -> Sent | None:
        """What this process tells the store's writer beside an event of `stream` it sends; None when this process
        appends it itself, its follower keeping the append here or failing to read it."""
        if (build := IN_APPEND.get(stream)) is None:
            return Sent()
        try:
            return None if (told := getattr(build(), "sent", None)) is None else told(fields)
        except Exception:  # the append made here reports it, and writes nothing beside the event
            logger.warning("EventLog: what follows %s was not read", key, exc_info=True)
            return None

    def followed(self, sent: Sent, new: bool, key: str) -> None:
        """What follows an append the store's writer committed, `new` when that write queued the event."""
        held_reads.drop(self.engine)
        try:
            sent.after(new)
        except Exception:
            logger.warning("EventLog: what follows %s was not done", key, exc_info=True)
        self._wake()

    def publish(
        self,
        stream: str,
        fields: Mapping[str, Any],
        *,
        event_id: str | None = None,
        then: Callable[[Connection, int], None] | None = None,
        atomic: bool = False,
    ) -> int | None:
        """Append one event and return its cursor, or None when it was not appended; never raises.
        A store another writer holds locked is waited out, so the call blocks until the lock clears.

        `event_id` is the caller's, else the fields', else minted; a row with that `event_id` still in the outbox
        is not appended again and its cursor is returned; once the stream acked it, the same `event_id` appends again. Encoding sits inside the `try`: fields JSON refuses must
        fail open like an outage. The stream's `write_in_append` writer, then `then`, write what follows from the event in
        the append's own transaction, so all of it takes the write lock once; when one raises, its writes alone are
        rolled back and the event is still appended, unless SQLite rolled back the whole transaction, which fails the
        append. With `atomic`, a `then` that raises fails the append too, so its writes and the event land together or
        neither does. Neither runs for an event still in the outbox: its transaction holds no write lock to write under.

        A process that routes to the store's writer has it make the append, except one with a `then`, which is part of
        a board write made here.
        """
        try:
            key = event_id or str(fields.get("event_id") or "") or uuid.uuid4().hex
            while True:
                try:
                    if then is None and (made := self._sent_to_writer(stream, fields, key)) is not None:
                        return made[0]  # `followed` has woken the readers
                    write = None
                    if build := IN_APPEND.get(stream):
                        try:
                            write = build()  # before the transaction: building it may read other stores
                        except Exception:
                            logger.warning("EventLog: what follows %s was not written", key, exc_info=True)
                    with self.engine.begin() as db:
                        cursor, inserted = insert_event(db, stream, fields, key)
                        if write is not None and inserted:
                            _savepoint(db, key, write, db, key, fields)
                        if then is not None and cursor is not None and inserted:
                            if atomic:
                                then(db, cursor)
                            else:
                                _savepoint(db, key, then, db, cursor)
                    break
                except (OperationalError, sqlite3.OperationalError) as exc:
                    reason = getattr(exc, "orig", exc)  # without the statement and its parameters
                    if "database is locked" not in str(reason):
                        raise
                    logger.warning("EventLog: append to %s waits on a locked store: %s", stream, reason)
                    time.sleep(RETRY_DELAY)  # adr-exempt: retry
        except Exception as exc:  # fail open, see module docstring
            logger.warning("EventLog: append to %s failed (event dropped): %s", stream, exc)
            return None
        self._wake()
        return cursor

    def history_holds(self, event_ids: Collection[str]) -> set[str]:
        """The `event_ids` the history already holds: one indexed read, so a restarted writer republishes none of them."""
        column = machine_events.c.event_id
        with self.engine.connect() as db:
            return set(db.execute(select(column).where(column.in_(list(event_ids)))).scalars())

    def history_time(self, event_id: str) -> float | None:
        """When the event of `event_id` happened, None while the history holds none."""
        with self.engine.connect() as db:
            query = select(machine_events.c.occurred_on).where(machine_events.c.event_id == event_id)
            found = db.execute(query).scalar()
        return None if found is None else found.timestamp()

    def committed(self) -> None:
        """Wake the readers of this process after a transaction of the store inserted an event row (`insert_event`)."""
        self._wake()

    @property
    def appends(self) -> int:
        """How many appends and commits by other processes this log has seen: the `seen` for `wait_for_append`.

        Reading it starts the commit watch first, so a commit elsewhere after the read is counted, not taken into the
        watch's baseline."""
        self._watch()
        return self._appends

    def wait_for_append(self, seen: int, stop: StopEvent) -> None:
        """Return when `appends` has moved past `seen` or `stop` is set; no timer ends it.

        Read `appends` before the poll it precedes, so an append that lands during that poll still ends this wait.
        """
        self._watch()
        stop.listen(self._notify)  # before the check below, so a stop between the check and the wait is not lost
        try:
            with self._appended:
                while self._appends == seen and not stop.is_set():
                    self._appended.wait()
        finally:
            stop.unlisten(self._notify)

    def run_on_wake(self, stop: StopEvent, step: Callable[[], object], failure: str, signal: str | None = None) -> None:
        """Run `step` now, then after each append or commit by another process, until `stop`; no timer ends the wait.
        With `signal`, a statement returning what `step` reads, it runs again only when that value moved, so no
        commit that changed something else wakes it (a log with no file to watch wakes on every append). A step that
        raises is logged as `failure` and run again after `RETRY_DELAY`. `appends` is read before each step, so a
        commit that lands during it ends the next wait at once. A kept child's wakes are counted under the thread's name,
        with no read of the events stream: a wake comes right after a commit, where a request would hold the connection
        `outbox.relay` publishes that commit on."""
        follower = threading.current_thread().name
        signal = signal if self.file else None
        while not stop.is_set():
            try:
                seen = self.appends if signal is None else self.signal_version(signal)
                step()
            except Exception:
                logger.exception(failure)
                # adr-exempt: retry
                stop.wait(RETRY_DELAY)
                continue
            if signal is None:
                self.wait_for_append(seen, stop)
            else:
                self._signal_watch().wait(signal, seen, stop)
            if stop.is_set():
                break
            if (child := self._wakes_child) is not None:
                WAKES.labels(child, follower).inc()

    def keep_wakes(self, child: str) -> None:
        """Count each later wake of this process as `child` in `follower_wakes.WAKES`, for the Page API to serve."""
        self._wakes_child = child

    @property
    def watching(self) -> bool:
        """Whether the commit watch runs: a follower or a signal read started it."""
        return self._watching

    @property
    def file(self) -> str | None:
        """The store's file, None for one in memory, which no other process reads."""
        database = make_url(self.url).database
        return None if database in (None, "", ":memory:") else database

    def signal_version(self, sql: str, within: Connection | None = None) -> int:
        """How many times the commit watch saw the value of `sql` move, read once per commit for every reader of the statement.
        The first read of a statement is on `within`'s connection when given: a reader in a write's transaction must not open
        another, whose connect hooks may write and would wait on the lock the transaction holds."""
        self._watch()
        first = (
            self._read_signal
            if within is None
            else lambda value: read_value(cast("sqlite3.Connection", within.connection.driver_connection), value)
        )
        return self._signal_watch().version(sql, first)

    def _signal_watch(self) -> Signals:
        with self._lock:
            if self._signals is None:
                self._signals = (
                    Signals()
                )  # a log no follower reads a signal from runs none of it, commit watch included
            return self._signals

    def _read_signal(self, sql: str) -> Any:
        connection = self.engine.raw_connection()
        try:
            return read_value(connection.driver_connection, sql)
        finally:
            connection.close()

    def _notify(self) -> None:
        with self._appended:
            self._appended.notify_all()

    def _wake(self) -> None:
        with self._appended:
            self._appends += 1
            self._appended.notify_all()

    def _watch(self) -> None:
        """Start, once, the thread that wakes waiters on another process's SQLite commit; nothing on an in-memory
        database, which has no other process to see. Returns once the thread has read its baseline (or
        failed to), so a commit after this call wakes waiters."""
        with self._lock:
            if self._watching:
                return
            self._watching = True
        if database := self.file:
            baseline = threading.Event()
            ended, release = os.pipe()
            # the thread sees the pipe end when the log is dropped or closed
            self._unwatch = weakref.finalize(self, os.close, release)
            threading.Thread(
                target=_watch_commits,
                args=(weakref.ref(self), database, self._fallback_interval, baseline, ended),
                name="eventlog-commit-watch",
                daemon=True,
            ).start()
            # adr-exempt: handshake
            baseline.wait(_SQLITE_BUSY_TIMEOUT)

    def read(self, name: str, streams: Sequence[str], *, live: bool = False) -> Reader:
        """A reader called `name` of `streams` on the attached stream, the one way a reader outside this module comes by
        one. A durable reader (`readers.DURABLE`) resumes where its consumer last acked; a `live` one reads only what is
        published after this call, for a reader that rebuilds its state from elsewhere and would discard the replay."""
        from starpulse.event_log.reader import Reader  # noqa: PLC0415 - the reader imports this module

        return Reader(self, name, streams, live=live)


_OUTBOX_INFO = "outbox"
_UNSTAMPED_INFO = "outbox.unstamped"
_COMMITTING_INFO = "outbox.committing"
_CLAIM_INFO = "outbox.claim"
_SAVEPOINTS_INFO = "outbox.savepoints"
#: The moment a statement runs, read by SQLite as it steps and spelled as a stored time (milliseconds, padded to
#: microseconds): the stamp's statement waits for the GIL before it reaches SQLite, and that wait is not the commit's.
_NOW = literal_column("strftime('%Y-%m-%d %H:%M:%f', 'now') || '000'")


#: The stamp of a commit's outbox rows, built once: it runs before every commit, under the write lock.
def _stamp(now: ColumnElement[str]) -> Update:
    return (
        update(event_outbox)
        .where(event_outbox.c.event_id.in_(bindparam("ids", expanding=True)))
        .values(at=now)
        .returning(event_outbox.c.event_id, epoch(event_outbox.c.at))
    )


_STAMP = _stamp(_NOW)


#: `insert_event`'s write, built once: every append runs it under the write lock, where building it costs more than
#: running it.
_INSERT_EVENT = (
    sqlite.insert(event_outbox)
    .values(seq=literal_column(f"(SELECT coalesce(max(seq), 0) + 1 FROM {event_outbox.name})"))
    .on_conflict_do_nothing()
    .returning(event_outbox.c.seq)
)


def _place_statement() -> sqlite.Insert:
    return (
        sqlite.insert(event_outbox)
        .values(seq=literal_column(f"(SELECT coalesce(max(seq), 0) + 1 FROM {event_outbox.name})"), at=_NOW)
        .on_conflict_do_nothing()
        .returning(event_outbox.c.seq, epoch(event_outbox.c.at))
    )


#: `queue_event`'s write at the commit, built once like `_INSERT_EVENT`: it runs under the write lock too.
_PLACE_EVENT = _place_statement()


def _scheduler(direct: Callable[[], Mapping[str, Any]]) -> Callable[[], PutSchedulerSettings]:
    return lambda: PutSchedulerSettings(changes=dict(direct()))


def _preferences_row(db: Connection) -> UiPreferences:
    columns = [ui_preferences.c[name] for name in UiPreferences.model_fields]
    row = db.execute(select(*columns).where(ui_preferences.c.slot == _ONE_ROW)).mappings().first()
    return UiPreferences() if row is None else UiPreferences.model_validate(dict(row))


def insert_event(db: Connection, stream: str, fields: Mapping[str, Any], key: str) -> tuple[int | None, bool]:
    """Insert the outbox row of event `key` in `db`'s open transaction and return its cursor and whether this call inserted
    it; a row still holding `key` is not inserted again. The caller's commit makes it durable: a state change that inserts
    its event here lands with it or not at all."""
    values = {"stream": stream, "event_id": key, "fields": dict(fields), "at": time.time()}
    values["claimed_by"] = db.info.get(_CLAIM_INFO)
    if (
        cursor := db.execute(_INSERT_EVENT, values).scalar()
    ) is None:  # in flight already, from this event's earlier append
        return db.execute(select(event_outbox.c.seq).where(event_outbox.c.event_id == key)).scalar(), False
    # the connection's return to the pool hands the row to the relay, which publishes it without reading it back
    db.info.setdefault(_OUTBOX_INFO, []).append(Entry(cursor, stream, key, values["fields"], values["at"]))
    db.info.setdefault(_UNSTAMPED_INFO, []).append(key)
    return cursor, True


def queue_event(db: Connection, stream: str, fields: Mapping[str, Any], key: str) -> None:
    """Queue the outbox row of event `key` to be inserted by `db`'s commit, with the commit's moment as its `at`, so the
    row costs one statement where `insert_event` and its stamp cost two; a row still holding `key` is not inserted again.
    The caller learns neither the cursor nor whether the row was new: `insert_event` is for a caller that needs them. A
    connection of an engine without `store_engine`'s commit hook inserts the row at once, as `insert_event` does."""
    if not event.contains(db.engine, "commit", _stamp_commit):
        insert_event(db, stream, fields, key)
        return
    db.info.setdefault(_OUTBOX_INFO, []).append(Entry(QUEUED, stream, key, dict(fields), 0.0))
    db.info.setdefault(_UNSTAMPED_INFO, []).append(key)


def store_engine(url: str, busy_timeout: float | None = None) -> Engine:
    """An engine on the store at `url` that waits on a locked SQLite database `busy_timeout` seconds, by default as long
    as the server does."""
    connect_args = {"timeout": _SQLITE_BUSY_TIMEOUT if busy_timeout is None else busy_timeout, "factory": _TIMED}
    if make_url(url).database in (None, "", ":memory:"):  # one in-memory database per connection: no pool to size
        engine = create_engine(url, connect_args=connect_args)
    else:
        size, overflow = POOL_BY_ROLE.get(_pool_role or "", (_POOL_SIZE, _POOL_OVERFLOW))
        engine = create_engine(url, connect_args=connect_args, pool_size=size, max_overflow=overflow)
    event.listen(engine, "connect", _sqlite_pragmas)
    _read_only_while_served(engine)
    event.listen(engine, "commit", _stamp_commit)
    event.listen(engine, "commit", lambda _: COMMITS.inc())
    event.listen(engine, "rollback", _forget_unstamped)
    event.listen(engine, "handle_error", _forget_refused_commit)
    event.listen(engine, "savepoint", _mark_savepoint)
    event.listen(engine, "rollback_savepoint", _rewind_savepoint)
    log_holders_on_lock(engine)
    return engine


def _read_only_while_served(engine: Engine) -> None:
    """Have a worker only read the store whose writer `serve` holds a socket for: a write it tries is refused."""
    if writer_client.serves(engine.url.database):
        event.listen(engine, "connect", _query_only)


def _query_only(dbapi_connection: Any, _record: Any) -> None:
    """Refuse every write and `BEGIN IMMEDIATE`, so this connection never takes the write lock; a WAL checkpoint still
    runs."""
    dbapi_connection.execute("PRAGMA query_only=ON")


def _forget_unstamped(db: Connection) -> None:
    """A rolled-back insert has nothing to stamp, and nothing to publish: a later commit on this connection, even a
    read's, must not write."""
    if gone := db.info.pop(_UNSTAMPED_INFO, None):
        db.info[_OUTBOX_INFO] = [row for row in db.info.get(_OUTBOX_INFO, ()) if row.event_id not in gone]


def _forget_refused_commit(context: ExceptionContext) -> None:
    """A COMMIT the driver refuses (a deferred foreign key, a full disk) rolls its transaction back with no rollback
    event, so the rows it stamped are not published when the connection returns to the pool. An error of a statement
    names it; one of a commit does not."""
    if context.statement is None and context.connection is not None:
        info = context.connection.info
        if gone := info.pop(_COMMITTING_INFO, None):
            info[_OUTBOX_INFO] = [row for row in info.get(_OUTBOX_INFO, ()) if row.event_id not in gone]


def _mark_savepoint(db: Connection, _name: None) -> None:
    """Note how many outbox rows the connection holds as a savepoint begins. SQLAlchemy names the savepoints of a checkout
    `sa_savepoint_1`, `_2`, ... but gives `savepoint` no name, so this counts them as it does."""
    marks = db.info.setdefault(_SAVEPOINTS_INFO, {})
    marks[f"sa_savepoint_{len(marks) + 1}"] = len(db.info.get(_OUTBOX_INFO, ()))


def _rewind_savepoint(db: Connection, name: str, _context: object) -> None:
    """The outbox rows inserted since savepoint `name` began, inside it or a savepoint within it, are rolled back with
    it, so none is published."""
    if (mark := db.info.get(_SAVEPOINTS_INFO, {}).get(name)) is not None and _OUTBOX_INFO in db.info:
        del db.info[_OUTBOX_INFO][mark:]


def _stamp_commit(db: Connection) -> None:
    """Set the `at` of the outbox rows this transaction inserted to now, the last moment before they commit, so an
    event's publish latency and age never count its writer's transaction, and insert the rows it queued with that `at`."""
    ids = db.info.pop(_UNSTAMPED_INFO, None)
    db.info[_COMMITTING_INFO] = ids  # the rows this COMMIT takes, which `_forget_refused_commit` drops if it fails
    if not ids:
        return
    rows = db.info[_OUTBOX_INFO]
    inserted = [row.event_id for row in rows if row.id != QUEUED and row.event_id in ids]
    if any(row.id == QUEUED for row in rows):
        db.info[_OUTBOX_INFO] = [placed for row in rows if (placed := _place(db, row)) is not None]
    if inserted:
        at = dict(db.execute(_STAMP, {"ids": inserted}).all())
        db.info[_OUTBOX_INFO] = [row._replace(at=at.get(row.event_id, row.at)) for row in db.info[_OUTBOX_INFO]]


def _place(db: Connection, row: Entry) -> Entry | None:
    """The queued `row` inserted, or None when the outbox holds its event still; a row already inserted is as it is."""
    if row.id != QUEUED:
        return row
    values = {
        "stream": row.stream,
        "event_id": row.event_id,
        "fields": row.fields,
        "claimed_by": db.info.get(_CLAIM_INFO),
    }
    placed = db.execute(_PLACE_EVENT, values).first()
    return None if placed is None else row._replace(id=placed[0], at=placed[1])


def read_only_engine(url: str) -> Engine:
    """An engine that can only read the SQLite store at `url`: it sets no journal mode and needs no migration."""
    return create_engine(f"sqlite:///file:{quote(str(make_url(url).database))}?mode=ro&uri=true")


def unpooled_engine(engine: Engine) -> Engine:
    """An engine on `engine`'s database that opens a connection for each use and closes it after. sqlite keeps the last
    bound parameter of every cached statement until that statement runs again on its connection, so a writer of large
    values on pooled connections parks a copy of one on each of them. An in-memory database is one
    connection already: `engine` itself."""
    if engine.url.database in (None, "", ":memory:"):
        return engine
    connect_args = {"timeout": _SQLITE_BUSY_TIMEOUT, "factory": _TIMED}
    unpooled = create_engine(engine.url, connect_args=connect_args, poolclass=NullPool)
    event.listen(unpooled, "connect", _sqlite_pragmas)
    _read_only_while_served(unpooled)
    log_holders_on_lock(unpooled)
    return unpooled
