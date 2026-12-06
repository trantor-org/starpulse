"""A card's derived fields, restated onto its `tasks` row in the transaction that changed what they derive from, so
a list reads them with no resolver pass. They leave `seq` alone: the machine stream has no Task Event to number."""

from collections.abc import Collection, Mapping
from typing import Any

from sqlalchemy import Connection, bindparam, select, update

from starpulse.event_log.readmodel.queries import ID, UUID
from starpulse.event_log.readmodel.tables import machine_tasks, tasks
from starpulse.machine_engine.model.board_lanes import lane_id
from starpulse.machine_engine.model.phase import phase_of
from starpulse.machine_engine.model.state_roles import StateRoles

#: The `tasks` columns a fold neither reads nor writes: derived.
STORED = ("phase", "substate", "skill", "prs")


def restate_phase(
    db: Connection, touched: Collection[str], drawn: Mapping[str, dict] | None, roles: StateRoles | None
) -> None:
    """Set each of `touched`'s phase, substate and skill flow from the machine rows it holds; null off the working lane.
    Nothing for a projector built with no machines to read them from."""
    if not touched or drawn is None or roles is None:
        return
    touched = list(touched)
    found = db.execute(
        select(ID, UUID, tasks.c.state).where(tasks.c.id.in_(touched))
    ).all()
    if not found:
        return
    held = {row.id: row.state for row in found}
    agents: dict[str, list[dict]] = {name: [] for name in drawn}
    mt = machine_tasks.c
    keys = {row.uuid: row.id for row in found}
    for row in db.execute(select(mt.machine, mt.task_id, mt.state, mt.active_at).where(mt.task_id.in_(keys))):
        if row.machine in agents:
            agents[row.machine].append({"task": keys[row.task_id], "state": row.state, "active": row.active_at})
    snapshot = {
        "flows": [{"name": name, "machine": machine, "agents": agents[name]} for name, machine in drawn.items()]
    }
    values = []
    for task, state in held.items():
        phase, substate, flow = (
            phase_of({"id": task}, snapshot) if lane_id(state) == roles.working else (None, None, None)
        )
        values.append({"task": task, "b_phase": phase, "b_substate": substate, "b_skill": flow and flow["name"]})
    db.execute(
        update(tasks)
        .where(tasks.c.id == bindparam("task"))
        .values(phase=bindparam("b_phase"), substate=bindparam("b_substate"), skill=bindparam("b_skill")),
        values,
    )


def store_prs(db: Connection, prs: Mapping[str, list[dict[str, Any]]]) -> None:
    """Set the pull requests each task's row holds: its card's scalar fields, as the store holds them when it is told."""
    if prs:
        db.execute(
            update(tasks).where(tasks.c.id == bindparam("task")).values(prs=bindparam("b_prs")),
            [{"task": task, "b_prs": found} for task, found in prs.items()],
        )
