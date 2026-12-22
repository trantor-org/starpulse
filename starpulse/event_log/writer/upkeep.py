"""The named writes of the store's upkeep: what a start repairs and the outbox rows a relay has settled. Those that
delete the read model's rows are in `readmodel/upkeep.py`. Their twins are in `rust/writer/src/upkeep.rs`."""

from typing import Any, ClassVar

from pydantic import field_serializer
from sqlalchemy import Connection, delete, update
from sqlalchemy.dialects import sqlite

from starpulse.event_log import machine_refs
from starpulse.event_log.tables import event_outbox, machine_geometry, stored
from starpulse.event_log.writer.writes import Write

__all__ = ["DeclareMachines", "PutGeometry", "SettleOutbox"]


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


class SettleOutbox(Write):
    """Delete the outbox rows of `published`, then clear `relay`'s claim on those of `failed`, which leaves them to the
    drain; None clears it on every row it still holds."""

    name: ClassVar[str] = "settle_outbox"
    published: list[str]
    relay: str | None
    failed: list[str] | None

    def apply(self, db: Connection) -> None:
        db.execute(delete(event_outbox).where(event_outbox.c.event_id.in_(self.published)))
        if self.relay is not None:
            held = update(event_outbox).where(event_outbox.c.claimed_by == self.relay)
            if self.failed is not None:
                held = held.where(event_outbox.c.event_id.in_(self.failed))
            db.execute(held.values(claimed_by=None))
