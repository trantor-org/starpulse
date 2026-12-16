"""The Runs context's seam with `serve`: the workflows each run adapter instance reports, kept in a JetStream key-value bucket.

`starpulse worker runs` and each adapter's own worker run the adapters, so `serve` never sees what they report directly. A `Publisher` stands in the
adapters' sink: it keeps what each instance last reported under its own key of the `STATE` bucket, which another process's
`Publisher` never overwrites, and `serve` and the Board writer watch the bucket and apply each change to their feed
(`Projected`) as the page's workflows and pools. A new process starts from the bucket's entries, so no restart blanks
the page.
"""

import json
import logging
import threading
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter, ValidationError

from starpulse.contracts import Dag, RunEvent
from starpulse.contracts.task_keys import TaskKeys
from starpulse.event_log.bucket import Bucket, Changes
from starpulse.event_log.wake import StopEvent

if TYPE_CHECKING:  # annotation only: the liveness reads the event log
    from starpulse.runs.model.opt_in import Liveness

logger = logging.getLogger(__name__)

#: The key of an instance's report in the `state` bucket is `RUNS` + its name.
RUNS = "runs."
_DAGS = TypeAdapter(list[Dag])


class Publisher:
    """Keeps each instance's last report in the `state` bucket, and appends the run events its sinks emit with `record`
    (`run_history.record` over the event log): it takes an event id and the entry, and says whether the store took it."""

    def __init__(self, bucket: Bucket, record: Callable[[str, Mapping[str, Any]], bool] | None = None) -> None:
        self._bucket = bucket
        self._record = record
        self._lock = threading.Lock()
        self._kept: dict[str, dict] = {}
        self._listeners: list[Callable[[str, list[str]], None]] = []

    def on_listing(self, listener: Callable[[str, list[str]], None]) -> None:
        """Call `listener(instance, workflow names)` whenever an instance lists its workflows without an error."""
        self._listeners.append(listener)

    def runs(self, instance: str, inner: Any) -> _Sink:
        """The sink the adapter of `instance` reports to; `inner` (the worker feed's) says how the board names its tasks."""
        return _Sink(self, instance, inner)

    def append(self, event_id: str, entry: Mapping[str, Any]) -> bool:
        """Append one run event of an instance to the Run History; false when the store did not take it."""
        if self._record is None:
            raise RuntimeError("this publisher has no Run History to append run events to")
        return self._record(event_id, entry)

    def report(
        self,
        instance: str,
        dags: list | None,
        error: str | None,
        pools: list | None,
    ) -> None:
        """Merge a report into the instance's kept one (None keeps the last dags and pools) and write it
        when it changed. A bucket that cannot be written is tried again on the next report."""
        with self._lock:
            last = self._kept.get(instance, {"dags": [], "pools": []})
            kept = {
                "dags": last["dags"] if dags is None else dags,
                "error": error,
                "pools": last["pools"] if pools is None else pools,
            }
            if kept != last:
                try:
                    self._bucket.put(f"{RUNS}{instance}", json.dumps(kept).encode())
                except Exception:
                    logger.warning("runs: the projection was not kept", exc_info=True)
                else:
                    self._kept[instance] = kept
        # every listing, changed or not: a reader that restores its saved workflows after the first one still prunes
        if dags is not None and error is None:
            for listener in self._listeners:
                listener(instance, [dag["name"] for dag in dags])


def drop_unnamed(bucket: Bucket, names: set[str]) -> list[str]:
    """Delete the report of each instance not in `names` and return those instances; a bucket that cannot be read drops none."""
    try:
        kept = [key.removeprefix(RUNS) for key in bucket.entries(RUNS + ">")]
        dropped = [instance for instance in kept if instance not in names]
        for instance in dropped:
            bucket.delete(f"{RUNS}{instance}")
    except Exception:
        logger.warning("runs: the kept workflows were not listed", exc_info=True)
        return []
    return dropped


class _Sink:
    """What a run adapter reports to: `emit`, `set_error`, `set_dags` and `keys`, as `contracts.RunEventsSink`, `contracts.RunsSink` and the feed's `InstanceRuns` have them."""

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
        """Show why the scheduler cannot be read, or with None that it can; the workflows and pools stay."""
        self._publisher.report(self._instance, None, error, None)

    def set_dags(
        self,
        dags: list | None,
        error: str | None,
        pools: list | None = None,
    ) -> None:
        self._publisher.report(self._instance, dags, error, pools)


class Projected:
    """Applies the worker's kept reports to the serving feed.

    `watched` maps an opt-in worker's instance to its `Liveness` (`starpulse.runs.model.opt_in`): the page
    shows why the worker is down as the instance's error the moment its process exits, also for an instance whose worker never reported.
    """

    def __init__(self, bucket: Bucket, feed: Any, watched: Mapping[str, Liveness] | None = None) -> None:
        self._bucket = bucket
        self._feed = feed
        self._watched = dict(watched or {})
        self._refused: set[str] = set()
        self._applying = threading.Lock()
        self._reports: dict[str, Any] = {}
        self._drawn: set[str] = set()
        self._applied = False

    def apply(self, changes: Changes) -> None:
        """Take the changed reports; one unreadable leaves its instance as it was. Applies run one at a time, so an older
        change set never sets the feed after a newer."""
        with self._applying:
            ours = {key.removeprefix(RUNS): value for key, value in changes.items() if key.startswith(RUNS)}
            if not ours and self._applied:  # a change to another context's key
                return
            self._applied = True
            for instance, value in ours.items():
                try:
                    if value is None:
                        self._reports.pop(instance, None)
                    else:
                        self._reports[instance] = json.loads(value)
                except ValueError:
                    logger.warning("runs: the report of %s was not read", instance)
            self._apply()

    def restore(self) -> None:
        """Apply what the bucket holds now; one that cannot be read leaves the feed as it was."""
        try:
            self.apply(self._bucket.entries(RUNS + ">"))
        except Exception:
            logger.warning("runs: the kept reports were not read", exc_info=True)

    def reapply(self) -> None:
        """Apply the kept reports again, when a watched worker's reason to count as down has changed."""
        with self._applying:
            self._apply()

    def _apply(self) -> None:
        reports = self._reports
        for instance, report in reports.items():
            if isinstance(report, dict) and isinstance(report.get("dags"), list):
                down = self._down(instance)
                self._feed.set_dags(
                    instance,
                    self._current(instance, report["dags"]),
                    report.get("error") or down,
                    report.get("pools"),
                )
        for instance in self._watched.keys() - reports.keys():
            self._feed.set_dags(instance, [], self._down(instance), None)
        # an instance whose report was dropped from the bucket draws nothing
        for instance in self._drawn - reports.keys() - self._watched.keys():
            self._feed.set_dags(instance, [], None, None)
        self._drawn = {instance for instance, report in reports.items() if isinstance(report, dict)}

    def _current(self, instance: str, dags: list) -> list:
        """The kept workflows, or none when they predate the contract: a body the page's model refuses is a 500 on
        every request until the worker reports again, and a sealed canary's worker never does. The warning is logged
        when an instance's workflows turn unreadable, not on each apply of the same body."""
        try:
            _DAGS.validate_python(dags)
        except ValidationError:
            if instance not in self._refused:
                self._refused.add(instance)
                logger.warning("runs: the kept workflows of %s predate the contract; showing none", instance)
            return []
        self._refused.discard(instance)
        return dags

    def _down(self, instance: str) -> str | None:
        liveness = self._watched.get(instance)
        return liveness.problem() if liveness else None

    def follow(self, stop: StopEvent) -> None:
        """Apply the kept reports now, then each change, until `stop`."""
        self._bucket.watch(self.apply, stop, RUNS + ">")
        for liveness in self._watched.values():
            liveness.follow(self.reapply, stop)
