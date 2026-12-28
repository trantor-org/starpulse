"""The Board writer beside a feed, for a page served without `starpulse worker board`: a harness, a bench or a test."""

import threading

from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.feed.held import HeldSnapshot
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.readmodel.changes import MemoryChanges
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.views.adapters.inbound.snapshots import Snapshots


def stored_snapshots(feed: BoardFeed, log: EventLog, stop: StopEvent) -> Snapshots:
    """Keep `feed`'s changes in this process as the Board writer publishes them, and the `Snapshots` the API streams them
    from; returns once the first change is kept."""
    changes = MemoryChanges()
    held = HeldSnapshot(feed, store=changes)
    writer = threading.Thread(target=held.run, args=(stop,), name="held-snapshot", daemon=True)
    writer.start()
    try:
        # adr-exempt: handshake
        if not held.started.wait(30):
            raise TimeoutError("the Board writer kept no change in 30 s")
        snapshots = Snapshots(changes)
    except BaseException:
        stop.set()
        writer.join(30)
        raise
    snapshots.folded = held.folded
    snapshots.readers.append(writer)
    return snapshots
