"""The stored Star Map geometry (`machine_geometry`): one layout per level, with the version it was worked out for."""

import time
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.dialects import sqlite

from starpulse.contracts.stamps import utc
from starpulse.event_log.tables import machine_geometry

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
    row = {"version": version, "layout": layout, "updated_on": utc(time.time())}
    upsert = sqlite.insert(machine_geometry).values(level=level, **row)
    with engine.begin() as db:
        db.execute(upsert.on_conflict_do_update(index_elements=[machine_geometry.c.level], set_=row))
