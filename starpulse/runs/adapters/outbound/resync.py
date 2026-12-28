"""Follows the asks that name an instance, so its adapter lists its source again: an in-process call from a producer in the
adapter's own process, and the stream signal (`resync_topic`) a producer in another process sends."""

import logging
import threading
from collections.abc import Callable

from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.runs.model.run_events import resync_topic

logger = logging.getLogger(__name__)

#: How long a relist holds the next one back, in seconds: a burst of stream messages or run events lists the source once
#: more, not once each; a relist reads the whole source, so the entries it waited out leave nothing unread.
RELIST_GAP = 10.0


def follow_resync(
    log: EventLog, instance: str, relist: Callable[[], object], stop: StopEvent, gap: float = RELIST_GAP
) -> Callable[[], None]:
    """Call `relist` once for each batch of asks naming `instance`, then wait `gap`; the asks that arrive meanwhile fold
    into the next call, and a failed call asks again. Returns the in-process ask; a signal on the instance's
    `resync_topic` is one too. Runs on a thread until `stop`; signals before this call are not heard."""
    if log.stream is None:
        raise RuntimeError(f"resync {instance}: the event log has no stream attached")
    asked = threading.Event()
    stop.listen(asked.set)
    if stop.is_set():
        asked.set()

    def relist_when_asked() -> None:
        while asked.wait() and not stop.is_set():
            asked.clear()
            try:
                relist()
            except Exception:  # a relist's bug must not stop the follower
                logger.exception("resync %s: relist failed", instance)
                asked.set()  # asks again, held back by the gap below
            stop.wait(gap)  # adr-exempt: debounce

    log.stream.listen(resync_topic(instance), asked.set)
    threading.Thread(target=relist_when_asked, name=f"{instance}-resync", daemon=True).start()
    return asked.set
