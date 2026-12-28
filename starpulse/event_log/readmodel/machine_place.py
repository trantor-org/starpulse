"""Places a `machine:events` entry on its task's `machine_tasks` row, in the transaction that appends the entry,
through the Rust rules (`_starpulse_events`)."""

from collections.abc import Mapping
from typing import Any

import _starpulse_events
from pydantic_core import to_json
from sqlalchemy import Connection, Engine, select

from starpulse.contracts.events.adapter_records import TaskKeys
from starpulse.event_log.log.events import STREAM
from starpulse.event_log.readmodel.machine_fold import Placer
from starpulse.event_log.schema.tables import event_outbox
from starpulse.machine_engine.model.state_roles import StateRoles


def copy(db: Connection, machine: str, key: str, agent: Mapping[str, Any]) -> None:
    """Make `agent` the row `machine` holds for `key`, unless the store's is as far along."""
    _starpulse_events.copy(db, machine, key, to_json(agent).decode())


class MachinePlacer:
    """Gives each appended machine event its place on `machine_tasks` and its card's phase, for the `drawn` machines, by the
    Rust rules the store's writer places by.

    No fold follows an append: a placement that fails leaves its event appended and its row as it was, and the task's
    next event places from that row.
    """

    def __init__(
        self, drawn: Mapping[str, dict], keys: TaskKeys | None = None, roles: StateRoles | None = None
    ) -> None:
        roles = roles or (StateRoles.of_drawn(drawn["board"]) if "board" in drawn else None)
        self._placer = Placer(drawn, keys, roles)

    def write(self, db: Connection, event_id: str, fields: Mapping[str, Any]) -> None:
        """Place the entry `event_id` just appended with `fields`, in `db`'s transaction, and mark its outbox row, so a
        replay of it places nothing. A resend that appends nothing never reaches it, so a trail step lands once."""
        _starpulse_events.place(db, self._placer.machines, event_id, to_json(dict(fields)).decode())


def place_logged(engine: Engine, placer: MachinePlacer) -> None:
    """Place every `machine:events` entry the log holds that no writer placed, in log order: for a store whose appends
    ran no writer of `placer`'s."""
    with engine.begin() as db:
        entries = db.execute(
            select(event_outbox.c.event_id, event_outbox.c.fields)
            .where(event_outbox.c.stream == STREAM, event_outbox.c.placed.is_not(True))
            .order_by(event_outbox.c.seq)
        ).all()
        for event_id, fields in entries:
            placer.write(db, event_id, fields)
