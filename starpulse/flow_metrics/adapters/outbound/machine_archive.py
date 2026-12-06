"""Archives the machine events the live store no longer needs: a Done Task's, whatever their age, and untasked ones past
the retention. An open Task keeps all of its events.

The Trajectory, Stays and daily report are stored as an event is recorded, so they read whole once its row has left.
"""

import time
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import Connection, Engine, Row, and_, delete, or_, select

from starpulse.event_log.event_log import Entry, archive_rows
from starpulse.event_log.readmodel.queries import done_uuids
from starpulse.event_log.tables import LATEST_ONLY_MACHINES, machine_events
from starpulse.flow_metrics.adapters.outbound import trajectory_points

__all__ = ["prune"]

#: The rows one write transaction removes, so a recorder waits on the prune only that long.
_BATCH = 1000
#: What an archived line's `stream` says its row came from, beside the event log's rows in the same day files.
_STREAM = "machine_events"


def prune(engine: Engine, retention: float, *, archive_dir: Path, done: str | None, now: float | None = None) -> int:
    """Write each Done Task's machine event, and each untasked one older than `retention` seconds, to its UTC day's file
    in `archive_dir`, then delete it; the rows deleted. `done` is the Board's done lane, None for a board without one."""
    c = machine_events.c
    cutoff = (time.time() if now is None else now) - retention
    leaving = and_(c.task_uuid.is_(None), c.occurred_at < cutoff)
    if done is not None:
        leaving = or_(leaving, c.task_uuid.in_(done_uuids(done)))
    pruned = last = 0
    while True:
        with engine.connect() as db:
            rows = db.execute(select(machine_events).where(c.id > last, leaving).order_by(c.id).limit(_BATCH)).all()
        if not rows:
            return pruned
        archive_rows(archive_dir, [_line(row) for row in rows])
        with engine.begin() as db:
            _keep_points(db, rows)
            db.execute(delete(machine_events).where(c.id.in_([row.id for row in rows])))
        pruned += len(rows)
        last = rows[-1].id


def _line(row: Row) -> Entry:
    fields = {name: value for name, value in row._mapping.items() if name not in ("id", "event_id", "occurred_at")}
    return Entry(row.id, _STREAM, row.event_id, fields, row.occurred_at)


def _keep_points(db: Connection, rows: Sequence[Row]) -> None:
    """Give each tasked row that has no Trajectory point one, as a release from before the points wrote it."""
    held: dict[str, set[tuple]] = {}
    for row in rows:
        task = row.task_uuid
        if task is None or row.machine in LATEST_ONLY_MACHINES:
            continue
        if task not in held:
            held[task] = {(p.at, p.machine, p.event) for p in trajectory_points.of_task(db, task)}
        if (row.occurred_at, row.machine, row.event) not in held[task]:
            trajectory_points.add(db, task, row.machine, row.event, row.state, row.machine_version, row.occurred_at)
