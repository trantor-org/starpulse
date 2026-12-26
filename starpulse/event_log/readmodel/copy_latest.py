"""Copies into `machine_tasks` the rows the `latest` bucket holds that the table lacks or holds behind. Each event since
places its row in both, so a row is copied once."""

import json
import logging
from itertools import batched

from sqlalchemy import Engine, func, select

from starpulse.event_log import latest, machine_refs
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.readmodel.tables import machine_tasks
from starpulse.event_log.readmodel.upkeep import CopyMachineRows
from starpulse.event_log.tables import stored
from starpulse.event_log.writer import client

logger = logging.getLogger(__name__)

#: The rows one write copies, so a writer waits on it only that long.
_BATCH = 200
#: An event placed while its row was copied leaves the table behind the bucket, which the next pass finds.
_PASSES = 3
#: How far apart two readings of one time may be, in seconds: the table keeps microseconds.
_SAME_S = 0.001


def copy_latest(engine: Engine) -> int:
    """Copy the rows of the bucket's machines the table lacks or holds behind; the number written. A row the copy wrote
    that the bucket has since dropped is deleted."""
    kept = latest.of(engine)
    copied = 0
    for machine in latest.MACHINES:
        written: set[str] = set()
        for _ in range(_PASSES):
            agents = {agent["id"]: agent for agent in kept.agents(machine)}
            held = _held(engine, machine)
            behind = {
                key
                for key, agent in agents.items()
                if (row := held.get(key)) is None
                or agent["steps"] > row[0]
                or stored(agent["active"] - _SAME_S) > row[1]
            }
            if not (due := behind | (written - agents.keys())):
                break
            for keys in batched(sorted(due), _BATCH, strict=False):
                # read at the write: an event may have changed a row since the pass began
                now = kept.many(machine, keys)
                client.write(engine, CopyMachineRows(machine=machine, rows={key: now.get(key) for key in keys}))
            copied += len(due)
            written = (written & agents.keys()) | behind  # a removed row is deleted once
    if copied:
        logger.info("copied %d session rows to machine_tasks", copied)
    return copied


def _held(engine: Engine, machine: str) -> dict[str, tuple[int, str]]:
    """The steps and last activity, as stored, of each row `machine_tasks` holds for `machine`, read as one row: each row
    fetched waits for the GIL."""
    mt = machine_tasks.c
    subject = func.coalesce(task_uuid.key_of(mt.task_id), mt.run)
    query = select(func.json_group_array(func.json_array(subject, mt.steps, mt.active_on))).where(
        mt.machine_id == machine_refs.id_of(machine)
    )
    with engine.connect() as db:
        return {key: (steps, active) for key, steps, active in json.loads(db.execute(query).scalar_one())}
