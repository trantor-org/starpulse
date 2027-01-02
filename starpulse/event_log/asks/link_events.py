"""The link asks the task actor has not yet answered: the `task:link-requests` stream.

`deliver` publishes a CloudEvent of type `EVENT` on `ingest.<board>.<source>.<type>.<task>`; the ingest appends it here with the producer as its
`source` and the CloudEvent id as its `request`. The API's link routes append the same entry themselves (`ask`), with
`api` as its `source`, and wait here for the answer. The task actor reads each entry as it is appended, writes the link or
refuses it, and answers with a `link-written` or `link-refused` entry of the `MACHINE` on `machine:events`, which it also
publishes at once on `starpulse.<board>.task.<uuid>.<event>`, as the bridge does behind every other event (its publish of
the same entry is then a duplicate JetStream drops). A request appended while the actor was down is not answered:
`deliver` stops waiting for it and asks again.
"""

import logging
import queue
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from starpulse.event_log.log import events as machine_events
from starpulse.event_log.readers import readers
from starpulse.event_log.wakes.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import Entry, EventLog

__all__ = ["REFUSED"]

STREAM = "task:link-requests"
#: The stream of the pull requests to link that `REFERENCE` documents name.
CITES = readers.DURABLE[readers.TASK_CITES][0]
#: How long the actor has to answer before an ask is unconfirmed.
WAIT_S = 10.0
#: The CloudEvents `type` of a link ask, which carries `task`, `role`, one of `ref` and `url`, `session` and `harness` in `data`.
EVENT = "link-requested"
#: The machine the task actor's answers are published under.
MACHINE = "task-link"
#: The CloudEvents `type` of a removal ask, which carries the same `data` as a link ask and names the link to remove.
UNREQUESTED = "link-unrequested"
WRITTEN = "link-written"
REMOVED = "link-removed"
REFUSED = "link-refused"
logger = logging.getLogger(__name__)


def cite(log: EventLog, task: str, uuid: str, refs: Sequence[str]) -> None:
    """Ask the task actor to link the task `task`, of UUID `uuid`, to `refs`, the pull requests a `REFERENCE` document of
    it names. Nothing waits for it: the actor reads the ask durably, so one sent while it is down is linked later."""
    log.publish(CITES, {"task": task, "uuid": uuid, "refs": list(refs), "time": time.time()})


def follow_cites(cited: Callable[[str, str, Sequence[str]], None], log: EventLog, stop: StopEvent) -> threading.Thread:
    """Call `cited` with each `cite` ask, from where its reader last stopped, on a thread until `stop`; one the store
    cannot take yet is tried again."""

    def handle(entry: Entry) -> None:
        cited(entry.fields["task"], entry.fields["uuid"], entry.fields["refs"])

    reader = log.read(readers.TASK_CITES, readers.DURABLE[readers.TASK_CITES])
    run = partial(reader.run, handle, stop, transient=(OSError, SQLAlchemyError))
    thread = threading.Thread(target=run, name=readers.TASK_CITES, daemon=True)
    thread.start()
    return thread


def entry(request: str, data: Mapping[str, Any], at: float, source: str, event: str = EVENT) -> dict[str, Any]:
    """The fields of a link ask: its `data` as the session sent it, the id its answer names as `request`, its producer and the
    ask's `event` (`EVENT`, or `UNREQUESTED` to remove the link)."""
    return {**data, "request": request, "time": at, "source": source, "event": event}


class Answers:
    """The actor's answers, read by one consumer for every ask of this process and each handed to the ask it names: a
    consumer made and deleted for each ask costs its asker both round trips."""

    def __init__(self, log: EventLog, stop: StopEvent) -> None:
        self._log, self._stop = log, stop
        self._waiting: dict[str, queue.SimpleQueue[tuple[str, dict[str, Any]]]] = {}
        self._lock = threading.Lock()
        self._following = False

    def ask(
        self,
        data: Mapping[str, Any],
        event: str,
        *,
        wait_s: float = WAIT_S,
        stream: str = STREAM,
    ) -> tuple[str, dict[str, Any]] | None:
        """Append the ask `data` of type `event` to `stream` of the log and return the actor's answer to it: its event
        and data. None when the log refuses the ask or no answer comes within `wait_s`."""
        self._follow()  # before the append: no answer is missed
        request = uuid4().hex
        answered = self._waiting[request] = queue.SimpleQueue()
        try:
            if self._log.publish(stream, entry(request, data, time.time(), "api", event)) is None:
                return None
            return answered.get(timeout=wait_s)
        except queue.Empty:
            return None
        finally:
            del self._waiting[request]

    def _follow(self) -> None:
        with self._lock:
            if self._following:
                return
            reader = self._log.read("link-answers", [machine_events.STREAM], live=True)
            threading.Thread(target=reader.run, args=(self._hand, self._stop), name="link-answers", daemon=True).start()
            self._following = True

    def _hand(self, entry: Entry) -> None:
        fields = entry.fields
        if (waiting := self._waiting.get((fields.get("data") or {}).get("request"))) is not None:
            waiting.put((fields["event"], fields["data"]))


def follow(
    requested: Callable[[Mapping[str, Any]], None],
    log: EventLog,
    stop: StopEvent,
    stream: str = STREAM,
    name: str = "task-actor-links",
) -> threading.Thread:
    """Call `requested` with the fields of each ask appended to `stream` from now on, on a thread until `stop`; a raise is logged."""

    def handle(entry: Entry) -> None:
        try:
            requested(entry.fields)
        except Exception:  # an ask that fails is dropped, and its sender stops waiting for the answer
            logger.exception("%s: answering %s failed", stream, entry.fields.get("request"))

    thread = threading.Thread(
        target=log.read(name, [stream], live=True).run, args=(handle, stop), name=name, daemon=True
    )
    thread.start()
    return thread
