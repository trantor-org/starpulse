"""The events a Waiting task waits on: each machine event, as the subject the bridge publishes it on."""

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from starpulse.event_log.log.events import STREAM as MACHINE_STREAM
from starpulse.event_log.readers import readers
from starpulse.event_log.wakes.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import Entry, EventLog


def follow_until_events(
    seen: Callable[[str, str | None, float | None], None],
    subject_of: Callable[[Entry], str | None],
    log: EventLog,
    stop: StopEvent,
    after: threading.Event | None = None,
) -> threading.Thread:
    """Call `seen` with the subject, the `sha` its data names and the time it occurred, of each machine event recorded after
    this call, within the event's own latency. With `after`, read as the durable consumer `readers.UNTIL` once it is set: each event
    that consumer has not acked is handed over too, those recorded while the process was down among them."""

    def handle(entry: Entry) -> None:
        if subject := subject_of(entry):
            seen(subject, (entry.fields.get("data") or {}).get("sha"), entry.fields.get("time"))

    name = "board-until-events" if after is None else readers.UNTIL
    tail = log.read(name, [MACHINE_STREAM], live=after is None)

    def run() -> None:
        if after is not None:
            stop.listen(after.set)  # a stop wakes the wait below, which then sees it
            try:
                if not stop.is_set():  # a stop set before the listener was added calls nothing
                    after.wait()
            finally:
                stop.unlisten(after.set)
        if not stop.is_set():
            tail.run(handle, stop)

    thread = threading.Thread(target=run, name="board-until-events", daemon=True)
    thread.start()
    return thread
