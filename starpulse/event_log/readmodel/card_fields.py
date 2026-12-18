"""A card's derived fields, restated onto its `tasks` row in the transaction that changed what they derive from, so
a list reads them with no resolver pass. They leave `seq` alone: the machine stream has no Task Event to number."""

from collections.abc import Collection, Mapping
from typing import Any

from sqlalchemy import ColumnElement, Connection, bindparam, select, update

from starpulse.event_log import machine_refs
from starpulse.event_log.readmodel.queries import ID, STATE_KEY, UUID
from starpulse.event_log.readmodel.tables import machine_tasks, tasks
from starpulse.event_log.tables import machine_states, machines
from starpulse.machine_engine.model.phase import phase_of
from starpulse.machine_engine.model.state_roles import StateRoles

#: The `tasks` columns a fold neither reads nor writes: derived.
STORED = ("phase_id", "substate_id", "skill_id", "prs")


def _state_id(machine: str, key: str) -> ColumnElement[str]:
    """The id of the state the parameter `key` names of the machine the parameter `machine` names, null for none."""
    return (
        select(machine_states.c.id)
        .join(machines, machines.c.id == machine_states.c.machine_id)
        .where(machines.c.name == bindparam(machine), machine_states.c.key == bindparam(key))
        .scalar_subquery()
    )


# The statements `restate_phase` runs, built once: building them cost more than running them.
_HELD = select(ID, UUID, STATE_KEY).where(tasks.c.id.in_(bindparam("touched", expanding=True)))
_NAMED = select(
    machine_refs.name_of(machine_tasks.c.machine_id).label("machine"),
    machine_tasks.c.task_id,
    machine_refs.key_of(machine_tasks.c.state_id).label("state"),
    machine_tasks.c.active_on,
).where(machine_tasks.c.task_id.in_(bindparam("uuids", expanding=True)))
_RESTATE = (
    update(tasks)
    .where(tasks.c.id == bindparam("task"))
    .values(
        phase_id=_state_id("b_phase_of", "b_phase"),
        substate_id=_state_id("b_substate_of", "b_substate"),
        skill_id=select(machines.c.id).where(machines.c.name == bindparam("b_skill")).scalar_subquery(),
    )
)


def restate_phase(
    db: Connection, touched: Collection[str], drawn: Mapping[str, dict] | None, roles: StateRoles | None
) -> None:
    """Set each of `touched`'s phase, substate and skill flow from the machine rows it holds; null off the working lane.
    Nothing without machines to read them from."""
    if not touched or drawn is None or roles is None:
        return
    touched = list(touched)
    found = db.execute(_HELD, {"touched": touched}).all()
    if not found:
        return
    held = {row.id: row.state_key for row in found}
    agents: dict[str, list[dict]] = {name: [] for name in drawn}
    keys = {row.uuid: row.id for row in found}
    for row in db.execute(_NAMED, {"uuids": list(keys)}):
        if row.machine in agents:
            agents[row.machine].append(
                {"task": keys[row.task_id], "state": row.state, "active": row.active_on.timestamp()}
            )
    snapshot = {
        "flows": [{"name": name, "machine": machine, "agents": agents[name]} for name, machine in drawn.items()]
    }
    values = []
    inner = (drawn["board"].get("submachines") or [{}])[0].get("machine")
    for task, state in held.items():
        phase, substate, flow = phase_of({"id": task}, snapshot) if state == roles.working else (None, None, None)
        skill = flow["name"] if flow else None
        values.append(
            {
                "task": task,
                "b_phase_of": inner,
                "b_phase": phase,
                "b_substate_of": skill,
                "b_substate": substate,
                "b_skill": skill,
            }
        )
    db.execute(_RESTATE, values)


def store_prs(db: Connection, prs: Mapping[str, list[dict[str, Any]]]) -> None:
    """Set the pull requests each task's row holds: its card's scalar fields, as the store holds them when it is told."""
    if prs:
        db.execute(
            update(tasks).where(tasks.c.id == bindparam("task")).values(prs=bindparam("b_prs")),
            [{"task": task, "b_prs": found} for task, found in prs.items()],
        )
