"""The retention prune: a task Done or archived 30 days ago is deleted whole, and a pull request 30 days after it closes."""

import time
from pathlib import Path

from sqlalchemy import Engine, delete, exists, or_, select

from starpulse.contracts.stamps import iso_utc
from starpulse.event_log.readmodel.queries import state_named
from starpulse.event_log.readmodel.tables import tasks
from starpulse.event_log.store.board_tables import machine_states
from starpulse.event_log.tables import documents, metadata, pull_requests, task_links

__all__ = ["naming_task", "prune"]

_RETAIN = 30 * 86400.0
#: The tasks one write transaction deletes, so a writer waits on the prune only that long.
_BATCH = 200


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
    archived = tasks.c.state_id.in_(select(machine_states.c.id).where(machine_states.c.role == "final"))
    gone = or_(tasks.c.state_id == state_named(done), archived), tasks.c.entered_at < cutoff
    pruned = 0
    while True:
        with engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")  # no task leaves Done or Archived between its choice and its delete
            uuids = db.execute(select(tasks.c.uuid.label("uuid")).where(*gone).limit(_BATCH)).scalars().all()
            owned = db.execute(select(documents.c.path).where(documents.c.task_id.in_(uuids))).scalars().all()
            db.execute(delete(tasks).where(tasks.c.uuid.in_(uuids)))
        for path in owned if root is not None else ():  # once the rows are gone: a file outlives a rolled-back delete
            (root / path).unlink(missing_ok=True)
        pruned += len(uuids)
        if len(uuids) < _BATCH:
            break
    with engine.begin() as db:
        linked = exists().where(task_links.c.pull_request_id == pull_requests.c.id)
        closed = pull_requests.c.state.in_(("MERGED", "CLOSED")), pull_requests.c.updated_at < iso_utc(cutoff)
        pruned += db.execute(delete(pull_requests).where(*closed, ~linked)).rowcount
    return pruned
