"""Outbound runs adapters, one module per scheduler, and the Run History store."""

import time
from collections.abc import Callable

from starpulse.contracts.events.adapter_records import RunEventsSink, RunStatus
from starpulse.contracts.tasks.task_keys import TaskKeys, native_keys
from starpulse.runs.model import job_rows, run_events


def keys_of(runs: object) -> TaskKeys:
    """How the board `runs` reports to names its tasks, else a native board's default."""
    return getattr(runs, "keys", None) or native_keys()


def node(name: str, depends: list[str], status: RunStatus, raw: str | None = None) -> dict:
    """A graph node of a `Dag` for an engine that declares no phase kind, precondition, lock or history."""
    return {
        "name": name,
        "depends": depends,
        "status": status,
        "raw": raw,
        "kind": None,
        "precondition": None,
        "lock": None,
        "last": [],
    }


class Emitted:
    """The events an adapter has emitted for each workflow it reads, so a new reading emits only what it adds.

    A reading of a workflow is its `Dag` record; its events are the run entries `job_rows.report_entries` draws from it,
    so the history folds them to the row the record draws. A workflow is declared (`WorkflowChanged` with no facts, which
    keeps the start page an earlier import gave it) the first time it is read."""

    def __init__(self, sink: RunEventsSink, clock: Callable[[], float] = time.time) -> None:
        self._sink, self._clock = sink, clock
        self._held: dict[str, list[dict]] = {}
        self._declared: dict[str, float] = {}

    def emit(self, dag: dict) -> None:
        """Emit what `dag` adds to what was emitted for its workflow. Raises `OSError` when the Run History does not take
        an event; what it took is kept, so the next reading emits the rest."""
        name = dag["name"]
        # a declaration refused and tried again keeps its time, so it keeps its event id
        at = self._declared.setdefault(name, self._clock())
        _, *runs = job_rows.report_entries("", [dag], "", at)
        held = self._held.get(name)
        kept = [event for event in runs if event in (held or ())]
        if held is None:
            self._take(run_events.entry("WorkflowChanged", name, None, None, now=at))
        try:
            for event in runs:
                if event not in kept:
                    self._take(event)
                    kept.append(event)
        finally:
            self._held[name] = kept

    def close(self, workflow: str, run_id: str, began: float | None) -> None:
        """End as `aborted` a run the engine no longer has, at its start `began` since the engine gives no end. Raises
        `OSError` as `emit` does."""
        at = self._clock() if began is None else began
        self._take(run_events.entry("StepFinished", workflow, run_id, RunStatus.ABORTED, now=at))

    def _take(self, event: dict) -> None:
        if not self._sink.emit(event):
            raise OSError("the Run History did not take the event")
