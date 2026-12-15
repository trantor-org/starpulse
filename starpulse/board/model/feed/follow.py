"""Following a board's event stream into the feed, and the resume and run hooks around it."""

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from starpulse.board.model.feed.shared import logger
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
    """A feed that draws its state from the Run read model at start (`PushRuns`), before it reads its stream."""

    def resume(self) -> None: ...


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
    last one it acked, and none before: the stream keeps nothing a consumer did not ask for. A feed that draws
    its state from the Run read model (`Resumable`) restores it first. While the database cannot be
    reached the start retries every `RETRY_DELAY`; a later outage is `Reader.run`'s to retry. `stop` ends the reader.
    """
    feed.await_stream()
    stop = stop or StopEvent()

    def run() -> None:
        while not stop.is_set():
            try:
                if isinstance(feed, Resumable):
                    feed.resume()
                break
            except Exception as exc:  # the database is unreachable; the next attempt retries
                logger.warning("StarPulse: cannot reach the event log for %s, retrying: %s", stream, exc)
                # adr-exempt: retry
                stop.wait(RETRY_DELAY)
        else:
            return
        log.read(readers.board_feed(stream), [stream]).run(lambda entry: handle(str(entry.id), entry.fields), stop)

    thread = threading.Thread(target=run, name="board-feed", daemon=True)
    thread.start()
    return thread
