"""The stored Star Map geometry (`machine_geometry`): one layout per level, with the version it was worked out for."""

import time
from typing import Any

from sqlalchemy import Engine, select

from starpulse.event_log.schema.tables import machine_geometry
from starpulse.event_log.writer import client
from starpulse.event_log.writer.upkeep import PutGeometry

__all__ = ["keep", "layouts", "versions"]


def versions(engine: Engine) -> dict[str, str]:
    """The version each level is stored for."""
    with engine.connect() as db:
        rows = db.execute(select(machine_geometry.c.level, machine_geometry.c.version))
        return {level: version for level, version in rows}


def layouts(engine: Engine) -> dict[str, tuple[str, list[dict[str, Any]]]]:
    """Each stored level's version and layout."""
    with engine.connect() as db:
        rows = db.execute(select(machine_geometry.c.level, machine_geometry.c.version, machine_geometry.c.layout))
        return {level: (version, layout) for level, version, layout in rows}


def keep(engine: Engine, level: str, version: str, layout: list[dict[str, Any]]) -> None:
    """Store `layout` as the one `level` has, in place of any other version's."""
    client.write(engine, PutGeometry(level=level, version=version, layout=layout, updated_on=time.time()))
