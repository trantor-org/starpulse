"""Following a board's event stream into the feed, and the resume and run hooks around it."""

import threading
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from starpulse.board.model.feed.shared import BoardStore, logger
from starpulse.event_log import readers
from starpulse.event_log.wake import RETRY_DELAY, StopEvent

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.contracts.task_keys import TaskKeys
    from starpulse.event_log.event_log import EventLog


class InstanceRuns:
    """The feed as one runs adapter instance sees it: it publishes its workflows and errors under its own name."""

    def __init__(self, feed: BoardFeed, instance: str) -> None:
        self._feed = feed
        self._instance = instance

    @property
    def keys(self) -> TaskKeys | None:
        """How the board names its tasks, which the adapter reads out of a workflow id, branch or title; None takes every key."""
        return self._feed.keys

    @property
    def tied(self) -> frozenset[str]:
        """The workflows of this instance a Board event cues or that write one, whose recent runs the adapter reports."""
        return self._feed.tied(self._instance)

    def set_dags(
        self,
        dags: list | None,
        error: str | None,
        pools: list | None = None,
    ) -> None:
        self._feed.set_dags(self._instance, dags, error, pools)


class Followed(Protocol):
    """What `follow` needs of a feed: to be told the stream is not reached yet."""

    def await_stream(self) -> None: ...


@runtime_checkable
class Resumable(Protocol):
    """A feed that keeps its state across restarts (`PushedRuns`), so it restores what it saved before it reads its stream."""

    def resume(self, store: BoardStore, stream: str) -> int | None: ...

    def keep_saved(self, stop: StopEvent, debounce: float = ...) -> None: ...

    def checkpoint(self) -> None: ...


def follow(
    feed: Followed,
    log: EventLog,
    stream: str,
    handle: Callable[[str, dict], None],
    *,
    stop: StopEvent | None = None,
) -> threading.Thread:
    """Read `stream` of the event log into `feed` through `handle(entry_id, fields)` on a daemon thread and return it.

    The feed reads as the durable reader `readers.board_feed(stream)`, so it is given each entry published since the
    last one it acked, and none before: the stream keeps nothing a consumer did not ask for. A feed that keeps its
    state (`Resumable`) restores the state the last run saved in the log first, saves it after each batch and before the
    batch is acked, and keeps saving it until `stop` (a prune changes it with no entry). While the database cannot be
    reached the start retries every `RETRY_DELAY`; a later outage is `Reader.run`'s to retry. `stop` ends the reader.
    """
    feed.await_stream()
    stop = stop or StopEvent()

    def run() -> None:
        while not stop.is_set():
            try:
                if isinstance(feed, Resumable):
                    feed.resume(log.checkpoints, stream)
                break
            except Exception as exc:  # the database is unreachable; the next attempt retries
                logger.warning("StarPulse: cannot reach the event log for %s, retrying: %s", stream, exc)
                # adr-exempt: retry
                stop.wait(RETRY_DELAY)
        else:
            return
        if isinstance(feed, Resumable) and not stop.is_set():  # a saver begun after `stop` is one nothing waits for
            threading.Thread(target=feed.keep_saved, args=(stop,), name="board-state", daemon=True).start()
        reader = log.read(readers.board_feed(stream), [stream])
        reader.run(
            lambda entry: handle(str(entry.id), entry.fields),
            stop,
            after_batch=feed.checkpoint if isinstance(feed, Resumable) else None,
        )

    thread = threading.Thread(target=run, name="board-feed", daemon=True)
    thread.start()
    return thread


def _ledger_changes(sent: Mapping[str, Sequence[dict]], now: Mapping[str, Sequence[dict]]) -> dict[str, list[dict]]:
    """Per event, the rows of `now` that differ from the same key in `sent` (or are new). A row that left the page is
    not named: a page that holds it keeps it."""
    changed: dict[str, list[dict]] = {}
    for event, rows in now.items():
        before = {row["key"]: row for row in sent.get(event, ())}
        if found := [row for row in rows if before.get(row["key"]) != row]:
            changed[event] = found
    return changed
