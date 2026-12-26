"""A card's derived fields, restated onto its `tasks` row in the transaction that changed what they derive from, so
a list reads them with no resolver pass. A phase leaves `seq` alone, restated by a write that moves it; pull requests
have no such write, so restating them moves `seq` itself."""

from collections.abc import Collection, Mapping
from typing import Any

import _starpulse_events
from sqlalchemy import Connection, bindparam, func, select, update

from starpulse.event_log.readmodel.tables import tasks
from starpulse.machine_engine.model.state_roles import StateRoles
lazy from starpulse.event_log.readmodel.machine_fold import Machines  # it imports pydantic

#: The `tasks` columns a fold neither reads nor writes: derived.
STORED = ("phase_id", "phase_entered_on", "substate_id", "skill_id", "prs")


def restate_phase(
    db: Connection, touched: Collection[str], drawn: Mapping[str, dict] | None, roles: StateRoles | None
) -> None:
    """Set each of `touched`'s phase, substate and skill flow from the machine rows it holds, by the Rust rule; null off
    the working lane. Nothing without machines to read them from."""
    if touched and drawn is not None and roles is not None:
        machines = Machines(drawn, roles=roles)
        for key in touched:
            _starpulse_events.restate_phase(db, machines, key)


def store_prs(db: Connection, prs: Mapping[str, list[dict[str, Any]]]) -> None:
    """Set the pull requests each task's row holds: its card's scalar fields, as the store holds them when it is told.
    Each row moves to the next `seq`, which the followers of the rows publish it from."""
    if prs:
        newest = tasks.alias()
        after = select(func.max(newest.c.seq) + 1).scalar_subquery()
        db.execute(
            update(tasks).where(tasks.c.id == bindparam("task")).values(prs=bindparam("b_prs"), seq=after),
            [{"task": task, "b_prs": found} for task, found in prs.items()],
        )
