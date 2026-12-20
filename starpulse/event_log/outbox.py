"""Publishes the outbox rows through the stream and deletes each once the stream acked it.

A row is written in the transaction of the state change that raised the event (`insert_event`, `queue_event`), so the event is
published once that transaction commits and never when it rolls back. The drain follows the log's commit wake, so it
runs in one process whatever process wrote the row. A stream that is down leaves the rows, and the drain tries again; a row the stream refuses for good is logged and
deleted (its event stays in the log), so it never holds the rows behind it.
A restart finds the rows a crash left and publishes them: the stream's message ids absorb a row published but not yet deleted.

A process that appends also runs `relay`, which publishes its own committed rows from a thread of its own right after the commit, so
delivery does not wait on the drain's wake or on a delete; the drain stays as the backstop for what a crash or an outage left.
Each of those rows names its relay in `claimed_by`, and the drain leaves it alone while that process holds the lock file of
that name beside the database. A relay that could not publish a row clears the name; the kernel drops the lock of a process
that died, where the drain waits for it and then clears the name itself. Either way the drain publishes the row.
A row the store's writer queued (a run history append) names no relay, so the drain publishes it. Such a row has no other
way to the stream, so the drain sends each page in one burst on the relay's connection.
"""

import fcntl
import json
import logging
import os
import queue
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from prometheus_client import CollectorRegistry, Histogram
from sqlalchemy import Row, delete, select, update

from starpulse.event_log.event_log import Entry, EventLog, pool_role
from starpulse.event_log.stream import Rejected, Stream, subject_of
from starpulse.event_log.tables import event_outbox
from starpulse.event_log.wake import RETRY_DELAY, StopEvent

logger = logging.getLogger(__name__)
#: The newest row's id: it names a row that a number cannot, since an emptied outbox numbers from the start again.
NEWEST = f"(SELECT event_id FROM {event_outbox.name} ORDER BY seq DESC LIMIT 1)"
#: Moves when a row is written, deleted or given up by its relay, so the drain wakes for those and no other commit.
SIGNAL = f"SELECT count(*), count(claimed_by), {NEWEST} FROM {event_outbox.name}"
_BATCH = 500
#: The lock files a thread of this process waits on (`_await_death`).
_AWAITED: set[Path] = set()
#: Commit-to-ack seconds of each event this process published, by its pool role; under `serve` prometheus_client keeps
#: them in multiprocess mode, so the Page API serves every child's (`outbox_metrics`).
registry = CollectorRegistry()
LATENCY = Histogram(
    "starpulse_event_outbox_publish_seconds",
    "Seconds from an event's commit to the stream's ack",
    ["child"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
    registry=registry,
)


def drain(log: EventLog, stream: Stream) -> None:
    """Publish every row no live relay claims, in order, and delete the ones the stream took or refused for good; raises
    when the stream or the store does not answer."""
    after = 0
    while rows := pending_rows(log, after):
        after = rows[-1].seq
        # probed after the read, so a relay that died since is seen as dead
        live = {name for name in {row.claimed_by for row in rows} if name and _held(_relays(log) / name)}
        for name in live:
            _await_death(log, name)
        if unclaimed := [row for row in rows if row.claimed_by not in live]:
            _send(log, stream, unclaimed)


def _send(log: EventLog, stream: Stream, rows: Sequence[Row]) -> None:
    """Publish `rows` in one burst and delete those the stream took; one it refuses for good is logged and deleted."""
    done: list[str] = []
    try:
        _publish_burst(stream, rows, done.extend)
    except Rejected:  # a burst does not say which row it was, so the rest go one at a time
        for row in [row for row in rows if row.event_id not in done]:
            try:
                _publish_burst(stream, [row], done.extend)
            except Rejected:
                logger.exception("event outbox: event %s is refused by the stream and not published", row.event_id)
                done.append(row.event_id)
    finally:
        _delete(log, done)


def _epoch(at: datetime | float | None) -> float | None:
    """A drained row holds its time as a datetime, a relayed one as the epoch seconds its commit's stamp read back."""
    return at.timestamp() if isinstance(at, datetime) else at


def _message(row: Row | Entry) -> tuple[str, bytes, str]:
    body = json.dumps({"stream": row.stream, "event_id": row.event_id, "fields": row.fields, "at": _epoch(row.at)})
    return subject_of(row.stream), body.encode(), row.event_id


def _time(row: Row | Entry, stored: bool) -> None:
    # A copy the stream already held is not timed, even after a publish whose ack was lost; a row an earlier release
    # wrote has no time
    if stored and (at := _epoch(row.at)) is not None:
        LATENCY.labels(pool_role()).observe(max(time.time() - at, 0.0))


def follow(log: EventLog, stream: Stream, stop: StopEvent) -> None:
    """Drain now and after each commit that moved the outbox, until `stop`; a failed drain runs again after the log's retry delay."""
    log.run_on_wake(stop, lambda: drain(log, stream), "event outbox: publishing failed; retrying", SIGNAL)


def pending_rows(log: EventLog, after: int = 0) -> list:
    """The first rows past the cursor `after`, in publish order."""
    with log.engine.connect() as db:
        rows = select(event_outbox).where(event_outbox.c.seq > after).order_by(event_outbox.c.seq)
        return list(db.execute(rows.limit(_BATCH)))


def _relays(log: EventLog) -> Path:
    """The directory of the lock files the store's live relays hold."""
    return Path(f"{log.file}.relays")


def _held(lock: Path) -> bool:
    """Whether a live process holds `lock`; a file no process holds is removed."""
    try:
        fd = os.open(lock, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        lock.unlink(missing_ok=True)
        return False
    finally:
        os.close(fd)


def _await_death(log: EventLog, name: str) -> None:
    """Give up the rows of the live relay `name` once its process ends, so the drain wakes and publishes them: a death
    writes nothing to the store. A thread blocks on the lock until the kernel frees it."""
    lock = _relays(log) / name
    if lock in _AWAITED:
        return
    _AWAITED.add(lock)

    def wait() -> None:
        try:
            with lock.open() as held:
                fcntl.flock(held, fcntl.LOCK_SH)
            _give_up(log, name)
        except Exception as exc:  # the drain's next pass probes the lock again
            logger.warning("event outbox: the rows of a relay that ended were not given up: %s", exc)
        _AWAITED.discard(lock)

    threading.Thread(target=wait, name="event-relay-death", daemon=True).start()


def _claim(log: EventLog) -> str | None:
    """A new name whose lock file this process holds until it exits, after removing the files dead processes left."""
    if log.file is None:
        return None
    directory = _relays(log)
    directory.mkdir(parents=True, exist_ok=True)
    for left in directory.glob("[!.]*"):
        _held(left)
    name = uuid.uuid4().hex
    hidden = directory / f".{name}"  # locked under a name no probe reads, so none finds the file before its lock
    fcntl.flock(os.open(hidden, os.O_CREAT | os.O_RDWR, 0o664), fcntl.LOCK_EX)  # never closed: the lock is the liveness
    hidden.rename(directory / name)
    return name


def _delete(log: EventLog, event_ids: list[str]) -> None:
    if event_ids:
        with log.engine.begin() as db:
            db.execute(delete(event_outbox).where(event_outbox.c.event_id.in_(event_ids)))


def _give_up(log: EventLog, name: str | None, event_ids: list[str] | None = None) -> None:
    """Clear relay `name` from its rows, or from those of `event_ids`, which leaves them to the drain."""
    if name is None or event_ids == []:
        return
    rows = update(event_outbox).where(event_outbox.c.claimed_by == name)
    if event_ids:
        rows = rows.where(event_outbox.c.event_id.in_(event_ids))
    with log.engine.begin() as db:
        db.execute(rows.values(claimed_by=None))


def _publish_burst(stream: Stream, rows: Sequence[Row | Entry], remove: Callable[[list[str]], None]) -> None:
    """Send `rows` together, time each as its ack arrives and pass the event ids of those acked to `remove`, even when one raises."""
    done: list[str] = []

    def acked(n: int, stored: bool) -> None:
        _time(rows[n], stored)
        done.append(rows[n].event_id)

    try:
        stream.publish_all([_message(row) for row in rows], acked)
    finally:
        remove(done)


def relay(log: EventLog, stream: Stream) -> None:
    """Publish the rows this process commits from a thread of its own, each right after its commit, never waiting in the writer.

    The writer's connection hands it each row it committed (a row rolled back, savepoint or not, is not among them), so
    the thread reads nothing from the store before it publishes. A burst is sent
    without waiting for each ack, so its events do not wait on each other's; a commit made meanwhile waits for the burst.
    A publish that fails leaves its row for `follow`'s drain. A second thread deletes the acked rows and gives up the failed
    ones: each waits for the store's write lock, which would hold the next commit's publish behind it. It tries again until the
    store takes the write, since the drain leaves a claimed row alone.
    """
    committed: queue.SimpleQueue[list[Entry]] = queue.SimpleQueue()
    settled: queue.SimpleQueue[tuple[list[str], list[str]]] = queue.SimpleQueue()  # acked and failed event ids
    log.claim = _claim(log)
    log.relay = committed.put
    log.relayed_on = stream

    def run() -> None:
        while True:
            rows = committed.get()
            while not committed.empty():  # a burst shares one delete
                rows += committed.get_nowait()
            rows.sort(
                key=lambda row: row.id
            )  # the connections returned to the pool in any order; a burst goes in cursor order, bursts in ack order
            done: list[str] = []
            failed = [row.event_id for row in rows]
            try:
                _publish_burst(stream, rows, done.extend)
                failed = []
            except Exception as exc:  # the drain publishes what is left
                logger.warning("event outbox: relay left what failed of %d event(s) for the drain: %s", len(rows), exc)
            settled.put((done, failed))

    def settle() -> None:
        while True:
            done, failed = settled.get()
            while not settled.empty():
                more_done, more_failed = settled.get_nowait()
                done, failed = done + more_done, failed + more_failed
            while True:
                try:
                    _delete(log, done)
                    done = []  # a retry must not delete again: its event id may name a row appended since
                    _give_up(log, log.claim, failed)  # an acked row among them is already deleted
                    break
                except Exception as exc:
                    if (
                        log.file and not Path(log.file).exists()
                    ):  # nothing is left to settle into; a reachable store keeps its retry
                        logger.info("event outbox: relay stops settling: its store %s is gone", log.file)
                        return
                    logger.warning("event outbox: relay could not settle its rows; retrying: %s", exc)
                    # adr-exempt: retry
                    time.sleep(RETRY_DELAY)

    threading.Thread(target=run, name="event-relay", daemon=True).start()
    threading.Thread(target=settle, name="event-relay-delete", daemon=True).start()
