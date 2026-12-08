"""The Delivery context's seam with `serve`: the projection out and metrics across.

The Delivery worker (`starpulse worker pulls`) is the one writer of the pull store; `serve`
keeps the store read-only. What the worker projects, and what `serve` must say back to it, cross JetStream key-value
buckets (the ADR StarPulse Keeps Pull and Run State in JetStream Key-Value Buckets):

- the worker keeps its latest projection in the `state` bucket, a key per task and one for the answers; `serve` and the
  Board writer watch it and apply each change to their feed (`Projected`), so snapshots keep drawing pull request state;
- the worker puts the key of each save in the `saved` bucket (`announce_saves`); `serve` holds records in memory and
  takes those from the database again as each key arrives (`refresh_on_save`), so a pull request read follows a save by
  the push latency of the server;
- the actor's `/metrics` text is kept in the `METRICS` worker state for `serve` to relay.

Nothing here beats: an exit shows in the supervisor.
"""

import json
import logging
import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import OperationalError

from starpulse.event_log.bucket import Bucket, Changes
from starpulse.event_log.kept_text import kept_text
from starpulse.event_log.wake import RETRY_DELAY, StopEvent

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.event_log import Entry, EventLog
    from starpulse.pulls.adapters.outbound.pulls import PullStore
lazy from starpulse.event_log.event_log import Tail

logger = logging.getLogger(__name__)

#: A task's key in the `STATE` bucket is `PULLS` + its id.
PULLS = "pulls."
ANSWERS = "pulls.answers"
METRICS = "pulls.metrics"
#: The worker state holding, by stream, the id of the last entry a replay handed over: the `follow_events` streams.
CURSOR = "pulls.cursor"


class Publisher:
    """Keeps the feed's pull request projection in the `state` bucket, a key for each task that has pull requests."""

    def __init__(self, bucket: Bucket, feed: Any) -> None:
        self._bucket = bucket
        self._feed = feed
        self._kept: dict[str, str] | None = None

    def publish(self) -> None:
        """Put each key whose value changed and delete each that went. A bucket that cannot be written is tried again
        on the next call, with the keys that did not land."""
        wanted = {f"{PULLS}{task}": json.dumps(pulls, sort_keys=True) for task, pulls in self._feed.pulls().items()}
        wanted[ANSWERS] = json.dumps(self._feed.pull_answers(), sort_keys=True)
        try:
            if self._kept is None:  # a restart: keys the last worker put for tasks that have none now are deleted below
                self._kept = {key: value.decode() for key, value in self._bucket.entries().items() if key.startswith(PULLS)}
            for key, value in wanted.items():
                if self._kept.get(key) != value:
                    self._bucket.put(key, value.encode())
                    self._kept[key] = value
            for key in self._kept.keys() - wanted.keys():
                self._bucket.delete(key)
                del self._kept[key]
        except Exception:
            logger.warning("pulls: the projection was not kept", exc_info=True)


class Projected:
    """Applies the worker's kept projection to the serving feed."""

    def __init__(self, bucket: Bucket, feed: Any) -> None:
        self._bucket = bucket
        self._feed = feed
        self._applying = threading.Lock()
        self._pulls: dict[str, list[dict]] = {}
        self._answers: dict | None = None

    def apply(self, changes: Changes) -> None:
        """Take the changed keys into the feed; a value unreadable, or a pull that predates its `repo`, leaves its key as it
        was, since every board read would fail the snapshot contract until the worker keeps a new one. Applies run one at
        a time, so an older change set never sets the feed after a newer."""
        with self._applying:
            for key, value in changes.items():
                if key == ANSWERS:
                    self._answers = _read(value, dict, self._answers)
                elif key.startswith(PULLS):
                    task = key.removeprefix(PULLS)
                    if value is None:
                        self._pulls.pop(task, None)
                    elif (records := _read(value, list, None)) is not None and all(
                        isinstance(pull, dict) and "repo" in pull for pull in records
                    ):
                        self._pulls[task] = records
            self._feed.set_pulls(dict(self._pulls), self._answers)

    def restore(self) -> None:
        """Apply what the bucket holds now, for a process that reads the answers before its watch is running; a bucket that
        cannot be read leaves the feed as it was."""
        try:
            self.apply(self._bucket.entries())
        except Exception:
            logger.warning("pulls: the projection was not read", exc_info=True)

    def follow(self, stop: StopEvent) -> None:
        """Apply the kept projection now, then each change, until `stop`."""
        self._bucket.watch(self.apply, stop)


def _read(value: bytes | None, kind: type, kept: Any) -> Any:
    try:
        body = json.loads(value) if value is not None else None
    except ValueError:
        return kept
    return body if isinstance(body, kind) else kept


def announce_saves(store: PullStore, bucket: Bucket, stop: StopEvent) -> threading.Thread:
    """Put the key of each save `store` makes in `bucket`, for the serving store to refresh, on a thread until `stop`. A
    save only queues its keys, so a slow put never holds up the write that follows; the saves made while one put runs
    share the next, whose keys keep the order of their saves (`serve` reads each record again, so one put of a key stands
    for every save of it before). Keys a put did not land wait for the next save."""
    pending: dict[tuple[str, int], None] = {}
    lock = threading.Lock()
    saved = threading.Event()

    def queue(keys: list[tuple[str, int]]) -> None:
        with lock:
            pending.update(dict.fromkeys(keys))
        saved.set()

    def put(keys: list[tuple[str, int]]) -> None:
        for index, (repo, number) in enumerate(keys):
            try:
                bucket.put(f"{repo}.{number}", b"1")
            except Exception:
                logger.warning("pulls: a save was not announced", exc_info=True)
                with lock:
                    pending.update(dict.fromkeys(keys[index:]))
                return

    def run() -> None:
        stop.listen(saved.set)
        try:
            while True:
                saved.wait()
                saved.clear()
                with lock:
                    keys = list(pending)
                    pending.clear()
                if keys:
                    with store.timings.time("announce"):
                        put(keys)
                if stop.is_set() and not pending:
                    return
        finally:
            stop.unlisten(saved.set)

    store.subscribe_saves(queue)
    thread = threading.Thread(target=run, name="pull-saves-announced", daemon=True)
    thread.start()
    return thread


def refresh_on_save(store: PullStore) -> Callable[[Changes], None]:
    """The handler of each change to the `saved` bucket: it refreshes `store` with the records the saves made. Its first
    change set is every key put within the bucket's TTL, so a save between the store's load and the watch is not missed."""
    store.keep_listings()

    def handle(changes: Changes) -> None:
        keys = [key.rpartition(".") for key, value in changes.items() if value is not None]
        if keys:
            store.refresh([(repo, int(number)) for repo, _, number in keys])

    return handle


def follow_events(
    log: EventLog,
    feed: Any,
    handlers: Mapping[str, Callable[[Entry], None]],
    stop: StopEvent,
    *,
    resume: bool = False,
) -> list[threading.Thread]:
    """Hand each stream of `handlers` (name to handler) every entry the log retains, then each new one, until `stop`.
    Each waits for the Board replay: an event lands on the pull requests its task cites, which the feed knows only
    once it has read the Board. An entry applied twice leaves the store as once did, so replaying one is harmless.

    The replay of a stream's retention takes minutes (the `machine:events` stream holds a month), and a `PR_MERGED`
    published meanwhile would wait behind it. So each stream has a second thread on a `Tail.live` taken before the
    replay starts, which reads only what is appended from then on. A lock per stream lets one entry run at a time.

    The replay keeps its cursor in the `CURSOR` worker state before each poll, once the batch before is handed over. A
    write that finds the store locked is retried after `RETRY_DELAY` until it lands, so a lock never ends the replay.
    With `resume` (the pull store holds records) it starts after that cursor, so a restart reads only what was
    appended since; without it (a new or wiped store) it reads the whole retention again to rebuild the store."""

    class Kept(Tail):
        """A replay that writes its cursor after each batch: every entry up to it has been handed over."""

        kept: int | None = None

        def run(self, handle: Callable[[Entry], None], stop: StopEvent) -> None:
            super().run(handle, stop, after_batch=self._keep)

        def _keep(self) -> None:
            cursor = self.cursor
            while cursor != self.kept:
                try:
                    log.put_state_entry(CURSOR, self.stream, cursor)
                    self.kept = cursor
                except OperationalError as exc:  # another writer holds the store past its busy wait; a raise ends the replay
                    if "database is locked" not in str(exc):
                        raise
                    logger.warning("pulls: cannot keep the %s cursor, retrying in %ss: %s", self.stream, RETRY_DELAY, exc)
                    # adr-exempt: retry
                    if stop.wait(RETRY_DELAY):
                        return

    def run(stream: str, handle: Callable[[Entry], None], lock: threading.Lock, tail: Tail) -> None:
        feed.wait_replayed()

        def locked(entry: Entry) -> None:
            with lock:
                handle(entry)

        tail.run(locked, stop)

    _, kept = log.state(CURSOR) if resume else (0, None)
    cursors = kept if isinstance(kept, dict) else {}
    threads = []
    for stream, handle in handlers.items():
        lock = threading.Lock()
        live = Tail.live(log, stream)
        replay = Kept(log, stream, after=int(cursors.get(stream) or 0))
        for kind, tail in (("replay", replay), ("live", live)):
            name = f"pull-events-{stream}-{kind}"
            threads.append(threading.Thread(target=run, args=(stream, handle, lock, tail), name=name, daemon=True))
    for thread in threads:
        thread.start()
    return threads


def keep_metrics(
    log: EventLog,
    exposition: Callable[[], str],
    stop: StopEvent,
    turned: threading.Event,
) -> threading.Thread:
    """Write `exposition()` to the log after each turn the actor sets `turned` for, when it differs from what was last
    written, on a thread until `stop`."""

    def run() -> None:
        written: dict[str, Any] = {}

        def keep(name: str, read: Callable[[], Any]) -> None:
            try:
                if (value := read()) != written.get(name):
                    log.put_state(name, value)
                    written[name] = value
            except Exception:
                logger.warning("pulls: %s was not kept", name, exc_info=True)

        stop.listen(turned.set)  # a stop wakes the wait below, which then sees it
        try:
            while not stop.is_set():
                turned.wait()
                turned.clear()
                keep(METRICS, exposition)
        finally:
            stop.unlisten(turned.set)

    thread = threading.Thread(target=run, name="pull-metrics", daemon=True)
    thread.start()
    return thread


def metrics_of(log: EventLog) -> Callable[[], str]:
    """The worker's metrics text as last kept; empty before it kept any or when the log cannot be read."""
    return kept_text(log, METRICS)
