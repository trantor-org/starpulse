"""The Run read model: what each run and workflow `runs:events` entry leaves on their rows.

A row is a dict of its table's columns, a time as epoch seconds. `apply` is the whole fold: the append folds the rows an
entry moves, and a refold folds the whole Run History in order from no rows, so both leave the same rows.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from starpulse.contracts.stamps import iso_utc
from starpulse.runs.model import run_events

__all__ = ["Rows", "apply"]

#: The statuses of a run or step that is not over.
UNSETTLED = {"not_started", "queued", "running"}
#: The run columns an entry's fact fills, by the entry's name for it.
_RUN_COLUMNS = {
    "task": "task",
    "pr": "pr",
    "commit": "commit_sha",
    "attempt": "attempt",
    "failure": "failure",
    "url": "url",
    "params": "params",
}


@dataclass
class Rows:
    """The rows a fold reads and leaves, by their keys: `(instance, workflow, run_id)` and `(instance, workflow)`."""

    runs: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    workflows: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)


def apply(rows: Rows, entry: Mapping[str, Any]) -> None:
    """Fold `entry`, a well-formed `runs:events` entry with its `instance`, onto the rows it moves."""
    flow = (entry["instance"], entry["workflow"])
    rows.workflows[flow] = _workflow(rows.workflows.get(flow), entry)
    if entry["event"] in run_events.EVENTS:
        key = (*flow, entry["run_id"])
        rows.runs[key] = _run(rows.runs.get(key), entry)


def _workflow(row: dict[str, Any] | None, entry: Mapping[str, Any]) -> dict[str, Any]:
    """A workflow's row once `entry` is folded: a Step event only makes sure the row exists, `WorkflowDeclared` resets
    what it does not carry and `WorkflowChanged` keeps it."""
    blank = {"schedule": [], "pool": "", "rerun": None, "start_url": ""}
    if entry["event"] not in run_events.WORKFLOW_EVENTS:
        return row or blank
    carried = {key: entry[key] for key in run_events.WORKFLOW_FACTS if key in entry}
    return {**(blank if entry["event"] == "WorkflowDeclared" else row or blank), **carried}


def _run(held: dict[str, Any] | None, entry: Mapping[str, Any]) -> dict[str, Any]:
    """A run's row once `entry` is folded. A run's own start never reopens one that has ended, so entries that arrive
    out of order leave it ended; a step the entry names joins the row, with the dependencies it said it waits on. The
    engine's `raw` status goes with the status it explains: it is replaced whenever the status is, even by none."""
    row: dict[str, Any] = held or {
        "status": "not_started",
        "started_at": None,
        "finished_at": None,
        **dict.fromkeys(_RUN_COLUMNS.values()),
        "raw": None,
        "steps": {},
    }
    at, started = entry["time"], entry["event"] == "StepStarted"
    row = row | {column: entry[fact] for fact, column in _RUN_COLUMNS.items() if fact in entry}
    if (step := entry.get("step")) is None:
        if not started:
            return row | {"status": entry["status"], "raw": entry.get("raw"), "finished_at": at}
        reopens = row["status"] in UNSETTLED
        return row | {
            "status": entry["status"] if reopens else row["status"],
            "raw": entry.get("raw") if reopens else row["raw"],
            "started_at": row["started_at"] if row["started_at"] is not None else at,
        }
    prior = row["steps"].get(step) or {"depends": [], "status": "not_started", "started_at": None, "finished_at": None}
    # an adapter times a step it no longer reads as current at its run's start, so a repeat of the status names no start
    repeats = prior["status"] == entry["status"] and prior["started_at"] is not None
    began = entry.get("started", at if started and not repeats else None)
    if started and prior["status"] not in UNSETTLED:  # a late start never reopens a step that has ended, as for a run
        moved = prior | {
            "depends": entry.get("depends", prior["depends"]),
            "started_at": prior["started_at"] if prior["started_at"] is not None or began is None else iso_utc(began),
        }
        return row | {"steps": {**row["steps"], step: moved}}
    moved = prior | {
        "status": entry["status"],
        "raw": entry.get("raw"),
        "depends": entry.get("depends", prior["depends"]),
        "started_at": prior["started_at"] if began is None else iso_utc(began),
        "finished_at": prior["finished_at"] if started else iso_utc(at),
    }
    return row | {"steps": {**row["steps"], step: moved}}
