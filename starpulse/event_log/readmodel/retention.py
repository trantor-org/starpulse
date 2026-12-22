"""The retention prune: a task Done or archived 30 days ago is deleted whole, and a pull request 30 days after it closes."""

import time
from pathlib import Path

from sqlalchemy import Engine

from starpulse.contracts.stamps import iso_utc
from starpulse.event_log.readmodel.tables import tasks
from starpulse.event_log.readmodel.upkeep import PRUNE_BATCH, Prune
from starpulse.event_log.tables import metadata
from starpulse.event_log.writer import client

__all__ = ["naming_task", "prune"]

_RETAIN = 30 * 86400.0


def naming_task() -> dict[str, str]:
    """Each table whose key to `tasks` cascades from a task's row, by the column naming it."""
    return {
        key.parent.table.name: key.parent.name
        for held in metadata.tables.values()
        for key in held.foreign_keys
        if key.column.table is tasks and key.ondelete == "CASCADE"
    }


def prune(engine: Engine, done: str | None, *, root: Path | None = None, now: float | None = None) -> int:
    """Delete each task that entered the lane `done` names, or the final state of an archive, 30 days before `now`, with
    every row naming it and the doc files under `root` its `documents` rows name, and each pull request closed or merged that long ago that no remaining
    task links; the tasks and pull requests deleted. A board with no `done` lane prunes nothing."""
    if done is None:
        return 0
    cutoff = (time.time() if now is None else now) - _RETAIN
    change = Prune(done=done, entered_before=cutoff, closed_before=iso_utc(cutoff))
    pruned = 0
    while True:
        answer = client.write(engine, change)
        for path in answer["paths"] if root is not None else ():  # once the rows are gone: a file outlives a rollback
            (root / path).unlink(missing_ok=True)
        pruned += answer["tasks"] + answer["pulls"]
        if answer["tasks"] < PRUNE_BATCH:
            return pruned
