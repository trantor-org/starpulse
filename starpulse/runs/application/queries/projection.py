"""The Runs context's seam with the page: why each run adapter instance cannot be read, written to `run_errors`.

`starpulse worker runs` and each adapter's own worker run the adapters, so the page never sees what they report directly.
A `Publisher` stands in the adapters' sink: it appends the run events they emit to the Run History, and writes the reason
an instance cannot be read through the store's writer. The `runs` worker also writes why an opt-in worker is down
(`follow_worker`). Every reader asks the database (`event_log.store.run_errors`), and the Board writer wakes on a change
of its rows. The workflows are the Run read model's.
"""

import json
import logging
import threading
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import Engine

from starpulse.contracts import RunEvent
from starpulse.contracts.tasks.task_keys import TaskKeys
from starpulse.event_log.store import run_errors
from starpulse.event_log.store.run_errors import Kind
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.event_log.writer import client as writer_client
from starpulse.event_log.writer.writes import PutRunError

if TYPE_CHECKING:  # annotation only: the liveness reads the event log
    from starpulse.runs.model.opt_in import Liveness

logger = logging.getLogger(__name__)


class Publisher:
    """Appends the run events its sinks emit with `record` (`run_history.record` over the event log), which takes an event
    id and the entry and says whether the store took it, and keeps each instance's error in the database."""

    def __init__(self, engine: Engine, record: Callable[[str, Mapping[str, Any]], bool] | None = None) -> None:
        self._engine = engine
        self._record = record
        self._lock = threading.Lock()
        self._kept: dict[tuple[str, Kind], str | None] = {}

    def runs(self, instance: str, inner: Any) -> _Sink:
        """The sink the adapter of `instance` reports to; `inner` (the worker's feed) says how the board names its tasks."""
        return _Sink(self, instance, inner)

    def append(self, event_id: str, entry: Mapping[str, Any]) -> bool:
        """Append one run event of an instance to the Run History; false when the store did not take it."""
        if self._record is None:
            raise RuntimeError("this publisher has no Run History to append run events to")
        return self._record(event_id, entry)

    def report(self, instance: str, error: str | None, kind: Kind = "read") -> bool:
        """Keep `error` as why `instance` cannot be read, or with None that it can, when it changed; false when the store
        could not be written, so the next report tries again."""
        with self._lock:
            key = (instance, kind)
            if key in self._kept and self._kept[key] == error:
                return True
            try:
                writer_client.write(self._engine, PutRunError(instance=instance, kind=kind, error=error))
            except Exception:
                logger.warning("runs: the error was not kept", exc_info=True)
                return False
            self._kept[key] = error
            return True

    def follow_worker(self, instance: str, liveness: Liveness, stop: StopEvent) -> None:
        """Keep why `instance`'s opt-in worker is down, from the moment its process exits until one runs again."""
        writing = threading.Lock()  # an older reading never lands after a newer one

        def write() -> None:
            with writing:
                if not self.report(instance, liveness.problem(), "stopped"):
                    raise RuntimeError(f"why the {instance} worker is down was not kept")  # `follow` calls again

        liveness.follow(write, stop)


def drop_unnamed(engine: Engine, named: set[str], watched: set[str]) -> list[str]:
    """Delete each error of an instance not in `named`, and each `stopped` one of an instance not in `watched`, and return
    those instances; a store that cannot be read drops none."""
    try:
        dropped = [
            (instance, kind)
            for instance, kind in run_errors.held(engine)
            if instance not in named or (kind == "stopped" and instance not in watched)
        ]
        for instance, kind in dropped:
            writer_client.write(engine, PutRunError(instance=instance, kind=kind, error=None))
    except Exception:
        logger.warning("runs: the kept errors were not listed", exc_info=True)
        return []
    return sorted({instance for instance, _ in dropped})


class _Sink:
    """What a run adapter reports to: `emit`, `set_error` and `keys`, as `contracts.RunEventsSink` has them."""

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
