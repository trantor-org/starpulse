"""Follows the asks that name an instance, so its adapter lists its source again: an in-process call from a producer in the
adapter's own process, and the `runs:resync` entries a producer in another process writes."""

import logging
import threading
from collections.abc import Callable
from typing import Any

from starpulse.event_log.event_log import EventLog
from starpulse.event_log.wake import StopEvent
from starpulse.runs.model.run_events import RESYNC

logger = logging.getLogger(__name__)

#: How long a relist holds the next one back, in seconds: a burst of stream messages or run events lists the source once
#: more, not once each; a relist reads the whole source, so the entries it waited out leave nothing unread.
RELIST_GAP = 10.0


def follow_resync(
    log: EventLog, instance: str, relist: Callable[[], object], stop: StopEvent, gap: float = RELIST_GAP
) -> Callable[[], None]:
    """Call `relist` once for each batch of asks naming `instance`, then wait `gap`; the asks that arrive meanwhile fold
    into the next call, and a failed call asks again. Returns the in-process ask; a `RESYNC` entry naming `instance` is
    one too. Runs on threads until `stop`; entries before this call are not read."""
    tail = log.read(f"resync-{instance}", [RESYNC], live=True)
    asked = threading.Event()
    stop.listen(asked.set)
    if stop.is_set():
        asked.set()

    def on_entry(entry: Any) -> None:
        if entry.fields.get("instance") == instance:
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

    threading.Thread(target=tail.run, args=(on_entry, stop), name=f"{instance}-resync-log", daemon=True).start()
    threading.Thread(target=relist_when_asked, name=f"{instance}-resync", daemon=True).start()
    return asked.set
