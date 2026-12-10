"""One reader of the event streams: a consumer of the events stream that hands each entry to a handler and acks it after.

`EventLog.read` makes one. A durable reader (`readers.DURABLE`) keeps its place in the stream across restarts and is
given again what it had not acked; a `live` reader starts at the newest message and rebuilds its state from elsewhere.
A batch is every message that has arrived, handled in stream order and acked once `after_batch` returned, so a crash
re-delivers at most one batch.
"""

import json
import logging
from collections import Counter
from collections.abc import Callable, Sequence

from starpulse.event_log.event_log import Entry, EventLog
from starpulse.event_log.stream import Received, subject_of
from starpulse.event_log.wake import RETRY_DELAY, StopEvent

logger = logging.getLogger(__name__)

#: The most messages a batch holds before its acks.
BATCH = 500


def entry_of(body: bytes) -> Entry:
    message = json.loads(body)
    # a message published before entries carried them has no `id` or `at`, and an outbox row from then has a null `at`
    return Entry(
        message.get("id", 0), message["stream"], message["event_id"], message["fields"], message.get("at") or 0.0
    )


class Reader:
    def __init__(self, log: EventLog, name: str, streams: Sequence[str], *, live: bool = False) -> None:
        if log.stream is None:
            raise RuntimeError(f"reader {name}: the event log has no stream attached")
        self.name = name
        self._inbox = log.stream.subscribe(name, [subject_of(stream) for stream in streams], live=live)
        self._held: list[Received] = []  # what `catch_up` or `catch_up_batches` was given and has not handled
        self._traced: set[type[Exception]] = set()  # exception types whose traceback `run` has logged
        self._suppressed: Counter[type[Exception]] = Counter()  # repeats since the last summary

    def _batch(self, wait: bool) -> list[Received]:
        batch: list[Received] = []
        while len(batch) < BATCH and (received := self._inbox.get(wait and not batch)) is not None:
            batch.append(received)
        return batch

    def catch_up(self, handle: Callable[[Entry], None]) -> None:
        """Pass `handle` every entry that has arrived, in stream order, then return. An entry `handle` raises on is kept,
        with the ones behind it, for the next call to hand again first."""
        while True:
            if not self._held:
                self._held = self._batch(wait=False)
            if not self._held:
                return
            handle(entry_of(self._held[0].body))
            self._held.pop(0).ack()

    def catch_up_batches(self, handle: Callable[[list[Entry]], None]) -> None:
        """Pass `handle` each batch of entries that has arrived, in stream order, then return; a batch is acked once
        `handle` returned. A batch `handle` raised on is kept for the next call to hand again first, so no later batch
        is handled before it."""
        while True:
            if not self._held:
                self._held = self._batch(wait=False)
            if not self._held:
                return
            handle([entry_of(received.body) for received in self._held])
            held, self._held = self._held, []
            for received in held:
                received.ack()

    def run_batches(self, handle: Callable[[list[Entry]], None], stop: StopEvent) -> None:
        """Pass `handle` each batch of entries until `stop` is set, acking a batch once `handle` returned. A batch `handle`
        raises on is logged and handed again after `RETRY_DELAY`, so no entry is dropped and the ones behind it wait."""
        stop.listen(self._inbox.close)
        if stop.is_set():
            self._inbox.close()
        while batch := self._batch(wait=True):
            entries = [entry_of(received.body) for received in batch]
            while not stop.is_set():
                try:
                    handle(entries)
                except Exception:
                    logger.exception("Reader %s: a batch of %d entries failed, trying again", self.name, len(entries))
                    # adr-exempt: retry
                    stop.wait(RETRY_DELAY)
                else:
                    for received in batch:
                        received.ack()
                    break

    def _note_failure(self, exc: Exception, entry: Entry) -> None:
        """Log the first failure of each exception type with its traceback; count the repeats for the batch summary,
        so a replay of thousands of bad entries writes one traceback, not thousands."""
        kind = type(exc)
        if kind in self._traced:
            self._suppressed[kind] += 1
            return
        self._traced.add(kind)
        logger.error("Reader %s: handler failed on entry %s", self.name, entry.id, exc_info=exc)

    def _summarize_failures(self) -> None:
        for kind, count in self._suppressed.items():
            logger.warning(
                "Reader %s: %d more handler failures of %s since the last summary; traceback logged once",
                self.name,
                count,
                kind.__name__,
            )
        self._suppressed.clear()

    def _handle(
        self, handle: Callable[[Entry], None], entry: Entry, stop: StopEvent, transient: tuple[type[BaseException], ...]
    ) -> bool:
        """Whether `handle` took the entry, a failure it logged included; False when `stop` came before it did."""
        while not stop.is_set():
            try:
                handle(entry)
            except transient as exc:
                logger.warning("Reader %s: sink down at entry %s, retrying: %s", self.name, entry.id, exc)
                # adr-exempt: retry
                stop.wait(RETRY_DELAY)
            except Exception as exc:  # a reader's bug must not stop the reader
                self._note_failure(exc, entry)
                return True
            else:
                return True
        return False

    def run(
        self,
        handle: Callable[[Entry], None],
        stop: StopEvent,
        transient: tuple[type[BaseException], ...] = (),
        after_batch: Callable[[], None] | None = None,
    ) -> None:
        """Read until `stop` is set, passing each entry to `handle`, then calling `after_batch` once per batch, then acking it.

        A handler that raises is logged and the loop goes on with the next entry, so one bad event never stops a reader.
        Only the first failure of each exception type logs a traceback; the repeats are counted in a summary line after
        each batch. A handler that raises one of `transient` (its sink is down, the entry is not bad) is tried again on
        the same entry after `RETRY_DELAY`, so the entries behind it wait and keep their order.
        """
        stop.listen(self._inbox.close)
        if stop.is_set():
            self._inbox.close()
        while batch := self._batch(wait=True):
            handled = 0
            for received in batch:
                if not self._handle(handle, entry_of(received.body), stop, transient):
                    break
                handled += 1
            self._summarize_failures()
            if handled < len(batch):  # stopped inside the batch: the rest, and this batch's acks, wait for the next run
                return
            if after_batch and not self._flushed(after_batch, stop):
                return
            for received in batch:
                received.ack()

    def _flushed(self, after_batch: Callable[[], None], stop: StopEvent) -> bool:
        """Whether `after_batch` returned before `stop`: one that raises is tried again after `RETRY_DELAY`, so no entry
        is acked that the state it left behind does not hold."""
        while not stop.is_set():
            try:
                after_batch()
                return True
            except Exception as exc:
                logger.warning("Reader %s: cannot finish a batch, retrying: %s", self.name, exc)
                # adr-exempt: retry
                stop.wait(RETRY_DELAY)
        return False

    def run_acked(
        self,
        handle: Callable[[Entry, Callable[[], None]], None],
        stop: StopEvent,
        transient: tuple[type[BaseException], ...] = (),
    ) -> None:
        """Read until `stop` is set, passing each entry and its `ack` to `handle`, which or what it queues calls `ack`
        once the entry is acted on; an entry not acked is delivered again after a restart. A failure is handled as in `run`."""
        stop.listen(self._inbox.close)
        if stop.is_set():
            self._inbox.close()
        while batch := self._batch(wait=True):
            for received in batch:
                taken = lambda entry, ack=received.ack: handle(entry, ack)  # noqa: E731
                if not self._handle(taken, entry_of(received.body), stop, transient):
                    return
            self._summarize_failures()
