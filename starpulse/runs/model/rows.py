"""The Run read model: what each run and workflow `runs:events` entry leaves on their rows.

A row is a dict of its table's columns, a time as epoch seconds. The fold is the Run crate's (`runs/write_rules`), the
one the writer applies: the append folds the rows an entry moves, and a refold folds the whole Run History in order from
no rows, so both leave the same rows.
"""

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import _starpulse_runs

from starpulse.contracts.values.store_values import RunStatus

__all__ = ["UNSETTLED", "Rows", "fold"]

#: The statuses of a run or step that is not over.
UNSETTLED = {RunStatus.NOT_STARTED, RunStatus.QUEUED, RunStatus.RUNNING}


@dataclass
class Rows:
    """The rows a fold reads and leaves, by their keys: `(instance, workflow, run_id)` and `(instance, workflow)`."""

    runs: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    workflows: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)


def fold(rows: Rows, entries: Iterable[Mapping[str, Any]]) -> Rows:
    """The rows `rows` are once `entries`, well-formed `runs:events` entries with their `instance`, fold onto them."""
    folding = _starpulse_runs.Folding(json.dumps([list(rows.runs.items()), list(rows.workflows.items())]))
    for entry in entries:  # one at a time, so a fold of the whole history never holds it all
        folding.apply(json.dumps(dict(entry)))
    runs, workflows = json.loads(folding.take())
    return Rows({tuple(key): row for key, row in runs}, {tuple(key): row for key, row in workflows})
