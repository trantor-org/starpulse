"""The retention prune: a task Done 30 days ago is deleted whole, and a pull request 30 days after it closes."""

import time

from sqlalchemy import Engine, column, delete, exists, select, table

from starpulse.contracts.stamps import iso_utc
from starpulse.event_log.readmodel.queries import state_named
from starpulse.event_log.readmodel.tables import tasks
from starpulse.event_log.tables import metadata, pull_requests, task_links

__all__ = ["naming_task", "prune"]

_RETAIN = 30 * 86400.0
#: The tasks one write transaction deletes, so a writer waits on the prune only that long.
_BATCH = 200
#: The tables with a column naming a task by its UUID but no key to `tasks`, so deleting its row leaves theirs.
BY_UUID = {
    "machine_events": "task_uuid",
    "machine_tasks": "task_id",
    "session_tasks": "task",
    "stream_events": "subject_id",
}
#: The tables that name a task by its key.
BY_KEY = {"retired_tasks": "key"}


def naming_task() -> dict[str, str]:
    """Each table the prune deletes a task's rows from, by the column naming it: the tables whose key to `tasks` cascades
    from its row, and those it deletes itself."""
    cascading = {
        key.parent.table.name: key.parent.name
        for held in metadata.tables.values()
        for key in held.foreign_keys
        if key.column.table is tasks and key.ondelete == "CASCADE"
    }
    return cascading | BY_UUID | BY_KEY


def prune(engine: Engine, done: str | None, *, now: float | None = None) -> int:
    """Delete each task that entered the lane `done` names 30 days before `now`, with every row naming it, and each
    pull request closed or merged that long ago that no remaining task links; the tasks and pull requests deleted.
    A board with no `done` lane prunes nothing."""
    if done is None:
        return 0
    cutoff = (time.time() if now is None else now) - _RETAIN
    gone = tasks.c.state_id == state_named(done), tasks.c.entered_at < cutoff
    pruned = 0
    while True:
        with engine.begin() as db:
            leaving = db.execute(
                select(tasks.c.uuid.label("uuid"), tasks.c.id.label("key")).where(*gone).limit(_BATCH)
            ).all()
            uuids, keys = [row.uuid for row in leaving], [row.key for row in leaving]
            for name, held in BY_UUID.items():
                rows = table(name, column(held))
                db.execute(delete(rows).where(rows.c[held].in_(uuids)))
            for name, held in BY_KEY.items():
                rows = table(name, column(held))
                db.execute(delete(rows).where(rows.c[held].in_(keys)))
            db.execute(delete(tasks).where(tasks.c.uuid.in_(uuids)))
        pruned += len(leaving)
        if len(leaving) < _BATCH:
            break
    with engine.begin() as db:
        linked = exists().where(task_links.c.pull_request_id == pull_requests.c.id)
        closed = pull_requests.c.state.in_(("MERGED", "CLOSED")), pull_requests.c.updated_at < iso_utc(cutoff)
        pruned += db.execute(delete(pull_requests).where(*closed, ~linked)).rowcount
    return pruned
