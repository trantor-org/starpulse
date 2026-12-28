"""An in-memory `Stream` with interest retention: a message no consumer filters is dropped on publish."""

import itertools
import json
import threading
import time
import weakref
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, suppress
from functools import partial
from typing import Any, NamedTuple
from unittest import mock

from sqlalchemy import delete, select

from starpulse.event_log.database.pinned import writing
from starpulse.event_log.log.event_log import Entry, EventLog
from starpulse.event_log.outbox.outbox import NEWEST
from starpulse.event_log.outbox.stream import SUBJECT_PREFIX, Lag, Received, Rejected, Unavailable, subject_of
from starpulse.event_log.readers.reader import entry_of
from starpulse.event_log.readers.readers import DURABLE
from starpulse.event_log.schema.tables import event_outbox
from starpulse.event_log.wakes.wake import StopEvent

__all__ = ["appended", "streamed"]


class Message(NamedTuple):
    subject: str
    body: bytes
    msg_id: str
    at: float
    seq: int


def _matches(filter_subject: str, subject: str) -> bool:
    if filter_subject.endswith(".>"):
        return subject.startswith(filter_subject[:-1])
    return filter_subject == subject


class MemoryInbox:
    def __init__(self, stream: MemoryStream, consumer: str) -> None:
        self._stream, self._consumer = stream, consumer
        self.closed = False

    def get(self, wait: bool = True) -> Received | None:
        stream = self._stream
        if not wait:
            stream.settle()
        with stream.arrived:
            while not self.closed:
                held, seen = stream.unacked[self._consumer], stream.delivered[self._consumer]
                if seen < len(held):
                    message = held[seen]
                    stream.delivered[self._consumer] = seen + 1
                    return Received(message.body, partial(stream.ack, self._consumer, message), message.seq)
                if not wait:
                    return None
                stream.arrived.wait()
        return None

    def close(self) -> None:
        with self._stream.arrived:
            was, self.closed = self.closed, True
            self._stream.arrived.notify_all()
        if self._consumer.startswith("live-"):
            self._stream.drop(self._consumer)
        if not was:
            self._stream.released()


class MemoryStream:
    def __init__(self, consumers: Mapping[str, Sequence[str]] = {}) -> None:
        self.filters = {name: list(subjects) for name, subjects in consumers.items()}
        self.messages: list[Message] = []
        # ids a repeat is refused for, acked or not, as in JetStream's duplicate window
        self.published: set[str] = set()
        self.unacked: dict[str, list[Message]] = {name: [] for name in consumers}
        self.delivered = dict.fromkeys(consumers, 0)  # how many of a consumer's unacked messages its reader was handed
        self.down = False
        self.attempts = 0
        self.max_body = 1 << 20
        self.arrived = threading.Condition()
        self.listeners: dict[str, list[Callable[[], None]]] = {}
        self._live = itertools.count(1)
        self._last = 0

    def publish(self, subject: str, body: bytes, msg_id: str) -> bool:
        self.attempts += 1
        if self.down:
            raise Unavailable("down")
        if len(body) > self.max_body:
            raise Rejected("too large")
        with self.arrived:
            if msg_id in self.published:
                return False
            self.published.add(msg_id)
            wanting = [n for n, filters in self.filters.items() if any(_matches(f, subject) for f in filters)]
            self._last += 1  # a message no consumer filters takes a sequence too, as JetStream's does
            message = Message(subject, body, msg_id, time.time(), self._last)
            if not wanting:
                return True
            self.messages.append(message)
            for name in wanting:
                self.unacked[name].append(message)
            self.arrived.notify_all()
        return True

    def signal(self, topic: str) -> None:
        for callback in list(self.listeners.get(topic, ())):
            callback()

    def listen(self, topic: str, callback: Callable[[], None]) -> None:
        self.listeners.setdefault(topic, []).append(callback)

    def declare(self, consumer: str, filters: Sequence[str]) -> None:
        """Create a durable consumer, as `nats consumer add` does, before the entries it is to hold are published."""
        with self.arrived:
            self.filters[consumer], self.unacked[consumer], self.delivered[consumer] = list(filters), [], 0

    def subscribe(self, consumer: str, filters: Sequence[str], *, live: bool = False) -> MemoryInbox:
        with self.arrived:
            if live:
                consumer = f"live-{next(self._live)}-{consumer}"
                self.filters[consumer], self.unacked[consumer] = list(filters), []
            self.delivered[consumer] = 0  # a durable consumer hands again what it did not ack
        return MemoryInbox(self, consumer)

    def settle(self) -> None:
        """Make what was published to the stream's source readable; a stream with no source has nothing to do."""

    def released(self) -> None:
        """A reader closed its inbox."""

    def drop(self, consumer: str) -> None:
        with self.arrived:
            self.filters.pop(consumer, None)
            self.delivered.pop(consumer, None)
            for message in self.unacked.pop(consumer, []):
                if not any(message in held for held in self.unacked.values()):
                    self.messages.remove(message)

    def ack(self, consumer: str, message: Message) -> None:
        with self.arrived:
            held = self.unacked.get(consumer)
            if held is None or message not in held:
                return
            if held.index(message) < self.delivered[consumer]:
                self.delivered[consumer] -= 1
            held.remove(message)
            if message in self.messages and not any(message in other for other in self.unacked.values()):
                self.messages.remove(message)

    def lag(self, consumer: str) -> Lag:
        with self.arrived:
            held = self.unacked[consumer]
            return Lag(len(held), time.time() - held[0].at if held else 0.0)

    def consumers(self) -> Sequence[str]:
        return [name for name in self.filters if not name.startswith("live-")]


#: Moves when a row is written or deleted, so `follow` wakes for those and no other commit.
_SIGNAL = f"SELECT count(*), {NEWEST} FROM {event_outbox.name}"


def pending_rows(log: EventLog) -> list:
    """The outbox rows of `log`, in publish order."""
    with log.engine.connect() as db:
        return list(db.execute(select(event_outbox).order_by(event_outbox.c.seq)))


def drain(log: EventLog, stream: Any) -> None:
    """Stand in for the writer's relay: publish every outbox row of `log` in cursor order and delete those `stream` took
    or refused for good; raises when the stream or the store does not answer."""
    rows = pending_rows(log)
    done: list[str] = []
    try:
        for row in rows:
            at = row.at.timestamp() if row.at is not None else None
            body = json.dumps({"stream": row.stream, "event_id": row.event_id, "fields": row.fields, "at": at})
            with suppress(Rejected):  # refused for good: dropped
                stream.publish(subject_of(row.stream), body.encode(), row.event_id)
            done.append(row.event_id)
    finally:
        if done:
            with writing(log.engine) as db:
                db.execute(delete(event_outbox).where(event_outbox.c.event_id.in_(done)))


def follow(log: EventLog, stream: Any, stop: StopEvent) -> None:
    """`drain` now and after each commit that moved the outbox, until `stop`."""
    log.run_on_wake(stop, lambda: drain(log, stream), "event outbox: publishing failed; retrying", _SIGNAL)


#: The consumer of every message a `LogStream` carries, that nothing acks: what a test reads back with `appended`.
PROBE = "probe"


class LogStream(MemoryStream):
    """The stream of one `EventLog` in a test: the durable readers' consumers, fed from the log's outbox.

    The outbox drains on a thread once a reader subscribes, as the bridge's does, so a reader that waits is woken by
    the event. A read that does not wait (`Reader.catch_up`) drains first, and so does a live reader's subscription:
    what the log committed before it is not delivered to it.
    """

    def __init__(self, log: EventLog) -> None:
        durable = {name: [subject_of(s) for s in streams] for name, streams in DURABLE.items()}
        super().__init__({PROBE: [f"{SUBJECT_PREFIX}>"], **durable})
        self._held: EventLog | None = None
        self._opening, self._open = threading.Lock(), 0
        self._released: list[threading.Thread] = []  # followers told to stop, which `end` waits out
        self._log, self._stop, self._follower = (
            weakref.ref(log),
            StopEvent(),
            None,
        )  # a log nothing reads through ends with its owner

    def source(self) -> EventLog | None:
        return self._log()

    def rebind(self, log: EventLog) -> None:
        """Feed from `log` once the log this stream was made for is gone: another opening of the same database."""
        self._log = weakref.ref(log)

    def settle(self) -> None:
        if (log := self._log()) is not None:
            drain(log, self)

    def subscribe(self, consumer: str, filters: Sequence[str], *, live: bool = False) -> MemoryInbox:
        if live:
            self.settle()
        with self._opening:
            if self._follower is None and (log := self._log()) is not None:
                self._held = log  # a log with a reader is held for as long as a reader is
                args = (log, self, self._stop)
                self._follower = threading.Thread(target=follow, args=args, name="test-event-outbox", daemon=True)
                self._follower.start()
            self._open += 1
        return super().subscribe(consumer, filters, live=live)

    def released(self) -> None:
        """The outbox is fed while a reader reads, as the process that ends with its readers stops feeding it."""
        with self._opening:
            self._open -= 1
            if self._open == 0 and self._follower is not None:
                self._stop.set()
                self._released.append(self._follower)
                self._follower, self._stop, self._held = None, StopEvent(), None

    def end(self) -> None:
        self._stop.set()
        with self._opening:  # a reader's `subscribe` names its follower before the start it holds this lock through
            followers = [*self._released, self._follower]
        for follower in filter(None, followers):
            follower.join(timeout=10)


def stream_of(log: EventLog) -> LogStream:
    """The stream the test configuration attached to `log`."""
    assert isinstance(log.stream, LogStream)
    return log.stream


def appended(log: EventLog, *streams: str) -> list[Entry]:
    """Every entry appended to `log` in `streams` (all when none), oldest first, whether or not a reader acked it."""
    stream = stream_of(log)
    stream.settle()
    entries = [entry_of(message.body, message.seq) for message in stream.unacked[PROBE]]
    return [entry for entry in entries if not streams or entry.stream in streams]


class Replay:
    """What a test read back of the entries `log` appended in a stream: a cursor over `appended`, as the log's own tail was."""

    def __init__(
        self, log: EventLog, stream: str, *, after: int | None = None, streams: Sequence[str] | None = None
    ) -> None:
        self.log, self.streams, self.cursor = log, tuple(streams or (stream,)), after or 0

    @classmethod
    def live(cls, log: EventLog, stream: str, **kwargs: Any) -> Replay:
        """A replay that reads only what is appended after it was taken."""
        streams = kwargs.get("streams") or [stream]
        return cls(log, stream, after=max((e.id for e in appended(log, *streams)), default=0), **kwargs)

    def poll(self) -> list[Entry]:
        entries = [entry for entry in appended(self.log, *self.streams) if entry.id > self.cursor]
        self.cursor = max((entry.id for entry in entries), default=self.cursor)
        return entries

    def catch_up(self, handle: Callable[[Entry], None]) -> None:
        for entry in self.poll():
            handle(entry)


@contextmanager
def streamed(patch: Callable[[type, str, Any], object] | None = None) -> Generator[None]:
    """Every event log opened inside reads through a `LogStream` fed from its own outbox, ended on exit.

    `patch` sets `EventLog.__init__` and undoes it at the end of the test, as pytest's `monkeypatch.setattr` does; a test
    that patches the same method by another means passes it, so the two undo in the order they were made.
    """
    made: list[LogStream] = []
    original = EventLog.__init__

    shared: dict[str, LogStream] = {}  # one stream per database, as one NATS server serves every process on a board

    def attached(self: EventLog, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        kept = shared.get(self.url) if ":memory:" not in self.url else None
        if kept is None:
            kept = shared[self.url] = LogStream(self)
            made.append(kept)
        elif kept.source() is None:
            kept.rebind(self)
        self.stream = kept

    with ExitStack() as undo:
        if patch is None:
            undo.enter_context(mock.patch.object(EventLog, "__init__", attached))
        else:
            patch(EventLog, "__init__", attached)
        try:
            yield
        finally:
            for stream in made:
                stream.end()
