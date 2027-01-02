"""The Star Map geometry, worked out when a machine or the layout code changes and saved, so a start only reads it."""

from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any

from sqlalchemy import Engine

from starpulse.event_log.machines import geometry
from starpulse.views.model.board_layout import board_level
from starpulse.views.model.held_layout import Level
from starpulse.views.model.phase_layout import progress_of
from starpulse.views.model.sun_layout import skill_levels, steps_level

__all__ = ["hold", "save", "saved"]

type Machines = Mapping[str, Mapping[str, Any]]


def _levels(machines: Machines, roles: Mapping[str, Any], phase: str | None) -> list[Level]:
    progress = progress_of(machines, roles, phase)
    return [
        board_level(machines, roles.get("lanes")),
        *([progress] if progress else []),
        *skill_levels(machines, phase).values(),
        *(steps_level(name, machine) for name, machine in machines.items()),
    ]


def saved(engine: Engine, machines: Machines, roles: Mapping[str, Any], phase: str | None) -> bool:
    """Whether the store holds every level as these machines and this code lay it out."""
    stored = geometry.versions(engine)
    return all(stored.get(level.name) == level.version for level in _levels(machines, roles, phase))


def save(
    engine: Engine,
    machines: Machines,
    roles: Mapping[str, Any],
    phase: str | None,
    *,
    serving: bool = False,
    stop: Event | None = None,
) -> None:
    """Work out and store each level the store holds for other machines or code. With `serving`, this process draws these
    machines, so it holds what it works out too; without, what it holds stays as it was. Once `stop` is set, a serving
    process starts no further level."""
    stored = geometry.versions(engine)
    stale = [level for level in _levels(machines, roles, phase) if stored.get(level.name) != level.version]
    if serving:
        # one at a time: a pool's threads are joined at exit, so this process's stop would wait for all of them
        for level in stale:
            if stop and stop.is_set():
                return
            geometry.keep(engine, level.name, level.version, level.layout())
        return
    # each `work` runs in its own interpreter, under its own GIL, so threads run the searches side by side
    with ThreadPoolExecutor() as pool:
        for level, layout in zip(stale, pool.map(lambda level: level.work(), stale), strict=True):
            geometry.keep(engine, level.name, level.version, layout)


def hold(engine: Engine, machines: Machines, roles: Mapping[str, Any], phase: str | None) -> bool:
    """Hold each level the store has for these machines, for the requests to read; whether it had every one."""
    stored = geometry.layouts(engine)
    whole = True
    for level in _levels(machines, roles, phase):
        version, layout = stored.get(level.name, ("", []))
        if version == level.version:
            level.held.keep(version, layout)
        else:
            whole = False
    return whole
