"""The named writes of the store's upkeep: what a start repairs and a level's drawn layout. Those that
delete the read model's rows are in `readmodel/upkeep.py`. Their twins are in `program/src/upkeep.rs`."""

from typing import Any, ClassVar

from pydantic import field_serializer
from sqlalchemy import Connection
from sqlalchemy.dialects import sqlite

from starpulse.event_log.machines import machine_refs
from starpulse.event_log.schema.tables import machine_geometry, stored
from starpulse.event_log.writer.writes import Write

__all__ = ["DeclareMachines", "PutGeometry"]


class DeclareMachines(Write):
    """Give each machine, and each state it is drawn with, a row where it has none."""

    name: ClassVar[str] = "declare_machines"
    repeatable: ClassVar[bool] = True
    machines: dict[str, list[str]]

    def apply(self, db: Connection) -> None:
        for machine, states in self.machines.items():
            machine_refs.declare(db, machine, states)


class PutGeometry(Write):
    """Keep `layout` as the one `level` has, in place of any other version's."""

    name: ClassVar[str] = "put_geometry"
    repeatable: ClassVar[bool] = True
    level: str
    version: str
    layout: list[dict[str, Any]]
    updated_on: float

    @field_serializer("updated_on", when_used="json")
    def _moment(self, updated_on: float) -> str:
        return stored(updated_on)

    def apply(self, db: Connection) -> None:
        row = {"version": self.version, "layout": self.layout, "updated_on": self.updated_on}
        upsert = sqlite.insert(machine_geometry).values(level=self.level, **row)
        db.execute(upsert.on_conflict_do_update(index_elements=[machine_geometry.c.level], set_=row))
