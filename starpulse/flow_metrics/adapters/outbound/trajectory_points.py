"""Each task's Trajectory points, written as its machine events are recorded and kept after those rows leave.

A point holds codes where a machine-event row repeats text: the task in `trajectory_tasks`, its machine,
event, state and machine version in `trajectory_codes`. A task may hold two codes, as when its key's rows
move to a UUID that already has one, so a read takes the points of every code naming the task.
"""

import json

from sqlalchemy import Column, ColumnElement, Connection, Row, Select, bindparam, func, insert, select

from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import trajectory_codes, trajectory_points, trajectory_tasks

__all__ = ["add", "events", "of_task", "path_of"]

#: The next place among a task's points of one time, which keeps them in the order they were recorded.
_SEQ = (
    select(func.coalesce(func.max(trajectory_points.c.seq) + 1, 0))
    .where(trajectory_points.c.task == bindparam("point_task"), trajectory_points.c.at == bindparam("point_at"))
    .scalar_subquery()
)


def _code(db: Connection, column: Column, value: str | ColumnElement | None) -> int | None:
    if value is None:
        return None
    table = column.table
    held = db.execute(select(func.min(table.c.code)).where(column == value)).scalar()
    return held or db.execute(insert(table).values({column.name: value}).returning(table.c.code)).scalar_one()


def add(db: Connection, task: str, machine: str, event: str, state: str | None, version: str | None, at: float) -> None:
    """Write the point of `task`'s `event` on `machine` at `at`, in the caller's transaction."""
    codes = {"machine": machine, "event": event, "state": state, "version": version}
    values = {name: _code(db, trajectory_codes.c.text, value) for name, value in codes.items()}
    point = insert(trajectory_points).values(task=bindparam("point_task"), at=bindparam("point_at"), seq=_SEQ, **values)
    db.execute(point, {"point_task": _code(db, trajectory_tasks.c.task_uuid, task_uuid.of(task)), "point_at": at})


def events(since: float | None) -> Select:
    """Every Task's points at or after epoch `since` (None: all) as `(machine, key, at, event)`, oldest first."""
    p, t = trajectory_points.c, trajectory_tasks.c
    machine, event = trajectory_codes.alias("machine"), trajectory_codes.alias("event")
    query = (
        select(machine.c.text, task_uuid.key_of(t.task_uuid), p.at, event.c.text)
        .select_from(trajectory_points)
        .join(trajectory_tasks, t.code == p.task)
        .join(machine, machine.c.code == p.machine)
        .join(event, event.c.code == p.event)
        .order_by(p.at, p.task, p.seq)
    )
    return query if since is None else query.where(p.at >= since)


def of_task(db: Connection, task: str, machine: str | None = None) -> list[Row]:
    """The task's points, on `machine` or on every machine for None, oldest first, as `(at, machine, event, state,
    version)` rows."""
    names = ("machine", "event", "state", "version")
    texts = {name: trajectory_codes.alias(name) for name in names}
    p, t = trajectory_points.c, trajectory_tasks.c
    joined = trajectory_points
    for name, codes in texts.items():
        joined = joined.outerjoin(codes, codes.c.code == p[name])
    query = (
        select(p.at, *(codes.c.text.label(name) for name, codes in texts.items()))
        .select_from(joined)
        .where(p.task.in_(select(t.code).where(t.task_uuid == task_uuid.of(task))))
        .order_by(p.at, p.task, p.seq)
    )
    if machine is not None:
        query = query.where(texts["machine"].c.text == machine)
    return list(db.execute(query).all())


def path_of(db: Connection, task: str, machine: str) -> list[tuple[float, str, str | None]]:
    """`task`'s points on `machine`, oldest first, as `(at, event, state)`, read as one row so a busy server is waited
    on once rather than at every point."""
    texts = {name: trajectory_codes.alias(name) for name in ("machine", "event", "state")}
    p, t = trajectory_points.c, trajectory_tasks.c
    joined = trajectory_points
    for name, codes in texts.items():
        joined = joined.outerjoin(codes, codes.c.code == p[name])
    point = func.json_array(func.printf("%!.17g", p.at), texts["event"].c.text, texts["state"].c.text)  # the time whole
    query = (
        select(func.json_group_array(point).aggregate_order_by(p.at, p.task, p.seq))
        .select_from(joined)
        .where(p.task.in_(select(t.code).where(t.task_uuid == task_uuid.of(task))), texts["machine"].c.text == machine)
    )
    return [(float(at), event, state) for at, event, state in json.loads(db.execute(query).scalar_one())]
