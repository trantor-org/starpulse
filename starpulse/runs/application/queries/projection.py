"""The Runs context's seam with `serve`: why each run adapter instance cannot be read, kept in a JetStream key-value bucket.

`starpulse worker runs` and each adapter's own worker run the adapters, so `serve` never sees what they report directly.
A `Publisher` stands in the adapters' sink: it appends the run events they emit to the Run History, and keeps the reason
an instance cannot be read under its own `errors.` key of the `STATE` bucket, which another process's `Publisher` never
overwrites. `serve` and the Board writer watch the bucket and apply each change to their feed (`Projected`) as the page's
error. The workflows are the Run read model's, never the bucket's.
"""

import json
import logging
import threading
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from starpulse.contracts import RunEvent
from starpulse.contracts.tasks.task_keys import TaskKeys
from starpulse.event_log.bucket import Bucket, Changes
from starpulse.event_log.wake import StopEvent

if TYPE_CHECKING:  # annotation only: the liveness reads the event log
    from starpulse.runs.model.opt_in import Liveness

logger = logging.getLogger(__name__)

#: The key of why an instance cannot be read, in the `state` bucket, is `ERRORS` + its name.
ERRORS = "errors."


class Publisher:
    """Appends the run events its sinks emit with `record` (`run_history.record` over the event log), which takes an event
    id and the entry and says whether the store took it, and keeps each instance's error in the `state` bucket."""

    def __init__(self, bucket: Bucket, record: Callable[[str, Mapping[str, Any]], bool] | None = None) -> None:
        self._bucket = bucket
        self._record = record
        self._lock = threading.Lock()
        self._kept: dict[str, str | None] = {}

    def runs(self, instance: str, inner: Any) -> _Sink:
        """The sink the adapter of `instance` reports to; `inner` (the worker feed's) says how the board names its tasks."""
        return _Sink(self, instance, inner)

    def append(self, event_id: str, entry: Mapping[str, Any]) -> bool:
        """Append one run event of an instance to the Run History; false when the store did not take it."""
        if self._record is None:
            raise RuntimeError("this publisher has no Run History to append run events to")
        return self._record(event_id, entry)

    def report(self, instance: str, error: str | None) -> None:
        """Keep `error` as why `instance` cannot be read, or with None that it can, when it changed. A bucket that cannot
        be written is tried again on the next report."""
        with self._lock:
            if instance in self._kept and self._kept[instance] == error:
                return
            try:
                if error is None:
                    self._bucket.delete(f"{ERRORS}{instance}")
                else:
                    self._bucket.put(f"{ERRORS}{instance}", error.encode())
            except Exception:
                logger.warning("runs: the error was not kept", exc_info=True)
            else:
                self._kept[instance] = error


def drop_unnamed(bucket: Bucket, names: set[str]) -> list[str]:
    """Delete the error of each instance not in `names` and return those instances; a bucket that cannot be read drops none."""
    try:
        kept = [key.removeprefix(ERRORS) for key in bucket.entries(ERRORS + ">")]
        dropped = [instance for instance in kept if instance not in names]
        for instance in dropped:
            bucket.delete(f"{ERRORS}{instance}")
    except Exception:
        logger.warning("runs: the kept errors were not listed", exc_info=True)
        return []
    return dropped


class _Sink:
    """What a run adapter reports to: `emit`, `set_error` and `keys`, as `contracts.RunEventsSink` and the feed's `InstanceRuns` have them."""

    def __init__(self, publisher: Publisher, instance: str, inner: Any) -> None:
        self._publisher = publisher
        self._instance = instance
        self._inner = inner

    @property
    def instance(self) -> str:
        return self._instance

    @property
    def keys(self) -> TaskKeys | None:
        return getattr(self._inner, "keys", None)

    def emit(self, event: Mapping[str, Any]) -> bool:
        """Append the run or workflow `event` (a `RunEvent`'s fields but `instance`) as this instance's, under an id its
        content decides, so an event emitted again is the same one and the history keeps it once. An event outside the
        contract raises; false means the store did not take it."""
        entry = {**event, "instance": self._instance}
        RunEvent.model_validate(entry)
        return self._publisher.append(
            f"{self._instance}/{uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(entry, sort_keys=True))}", entry
        )

    def set_error(self, error: str | None) -> None:
        """Show why the scheduler cannot be read, or with None that it can."""
        self._publisher.report(self._instance, error)


class Projected:
    """Applies the worker's kept errors to the serving feed.

    `watched` maps an opt-in worker's instance to its `Liveness` (`starpulse.runs.model.opt_in`): the page
    shows why the worker is down as the instance's error the moment its process exits, also for an instance whose worker never reported.
    """

    def __init__(self, bucket: Bucket, feed: Any, watched: Mapping[str, Liveness] | None = None) -> None:
        self._bucket = bucket
        self._feed = feed
        self._watched = dict(watched or {})
        self._applying = threading.Lock()
        self._errors: dict[str, str] = {}
        self._drawn: set[str] = set()
        self._applied = False

    def apply(self, changes: Changes) -> None:
        """Take the changed errors; one unreadable leaves its instance as it was. Applies run one at a time, so an older
        change set never sets the feed after a newer."""
        with self._applying:
            ours = {key.removeprefix(ERRORS): value for key, value in changes.items() if key.startswith(ERRORS)}
            if not ours and self._applied:  # a change to another context's key
                return
            self._applied = True
            for instance, value in ours.items():
                try:
                    if value is None:
                        self._errors.pop(instance, None)
                    else:
                        self._errors[instance] = value.decode()
                except ValueError:
                    logger.warning("runs: the error of %s was not read", instance)
            self._apply()

    def restore(self) -> None:
        """Apply what the bucket holds now; one that cannot be read leaves the feed as it was."""
        try:
            self.apply(self._bucket.entries(ERRORS + ">"))
        except Exception:
            logger.warning("runs: the kept errors were not read", exc_info=True)

    def reapply(self) -> None:
        """Apply the kept errors again, when a watched worker's reason to count as down has changed."""
        with self._applying:
            self._apply()

    def _apply(self) -> None:
        for instance in self._errors.keys() | self._watched.keys() | self._drawn:
            self._feed.set_error(instance, self._errors.get(instance) or self._down(instance))
        self._drawn = set(self._errors)

    def _down(self, instance: str) -> str | None:
        liveness = self._watched.get(instance)
        return liveness.problem() if liveness else None

    def follow(self, stop: StopEvent) -> None:
        """Apply the kept errors now, then each change, until `stop`."""
        self._bucket.watch(self.apply, stop, ERRORS + ">")
        for liveness in self._watched.values():
            liveness.follow(self.reapply, stop)
