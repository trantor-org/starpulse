"""Moves the rows `machine_tasks` still holds for the machines kept in the `latest` bucket into it."""

from sqlalchemy import Engine, func, select

from starpulse.event_log import latest, machine_refs
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.readmodel.machine_fold import agent_of
from starpulse.event_log.readmodel.tables import machine_tasks
from starpulse.event_log.readmodel.upkeep import DropMachineRows
from starpulse.event_log.writer import client


def adopt_stored(engine: Engine) -> int:
    """Move the rows `machine_tasks` still holds for the machines kept in the bucket into it, a key a newer event put left as
    it is, and delete them; the number moved. A store that never held one moves none."""
    moved = 0
    kept = latest.of(engine)
    for machine in latest.MACHINES:
        with engine.connect() as db:
            mt = machine_tasks.c
            held = db.execute(
                select(
                    func.coalesce(task_uuid.key_of(mt.task_id), mt.run).label("task"),
                    machine_refs.key_of(mt.state_id).label("state"),
                    mt.steps,
                    mt.active_on,
                    mt.trail,
                    mt.step_data,
                ).where(mt.machine_id == machine_refs.id_of(machine))
            ).all()
            for row in held:
                kept.swap(
                    machine,
                    row.task,
                    lambda before, row=row, machine=machine: before or agent_of(machine, row.task, row),
                )
                moved += 1
        if held:  # no release writes these machines' rows now, so none arrived since the read
            client.write(engine, DropMachineRows(machine=machine))
    return moved
