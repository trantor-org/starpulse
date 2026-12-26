"""Places a `machine:events` entry on its task's `machine_tasks` row, in the transaction that appends the entry,
through the Rust rules (`_starpulse_events`)."""

from collections.abc import Mapping
from typing import Any

import _starpulse_events
from pydantic_core import to_json
from sqlalchemy import Connection, Engine, bindparam, select, update

from starpulse.contracts.adapters import MachineEvent, TaskKeys
from starpulse.event_log import latest
from starpulse.event_log.events import STREAM
from starpulse.event_log.readmodel.machine_fold import Placer, event_of
from starpulse.event_log.tables import event_outbox
from starpulse.machine_engine.model.state_roles import StateRoles

#: A placement's statement, built once: it runs in the append's transaction, under the store's write lock, where
#: building it costs more than running it.
_MARK = (
    update(event_outbox)
    .where(event_outbox.c.event_id == bindparam("of_event"), event_outbox.c.placed.is_not(True))
    .values(placed=True)
)


def save(db: Connection, machine: str, key: str, agent: Mapping[str, Any]) -> None:
    """Make `agent` the row `machine` holds for `key`, a task's (named by its UUID) when a Task row holds it, else a
    run's."""
    row = {field: agent[field] for field in ("state", "steps", "trail")}
    _starpulse_events.save(db, machine, key, agent["active"], to_json(row).decode())


class MachinePlacer:
    """Gives each appended machine event its place on `machine_tasks` and its card's phase, for the `drawn` machines, by the
    Rust rules the store's writer places by; a machine of `latest.MACHINES` is placed in the `latest` bucket instead.

    No fold follows an append: a placement that fails leaves its event appended and its row as it was, and the task's
    next event places from that row.
    """

    def __init__(
        self, drawn: Mapping[str, dict], keys: TaskKeys | None = None, roles: StateRoles | None = None
    ) -> None:
        self._drawn = drawn
        roles = roles or (StateRoles.of_drawn(drawn["board"]) if "board" in drawn else None)
        self._placer = Placer(drawn, keys, roles)

    def write(self, db: Connection, event_id: str, fields: Mapping[str, Any]) -> None:
        """Place the entry `event_id` just appended with `fields`, in `db`'s transaction, and mark its outbox row, so a
        replay of it places nothing. A resend that appends nothing never reaches it, so a trail step lands once."""
        # a `latest.MACHINES` entry sets only its session's row here
        _starpulse_events.place(db, self._placer.machines, event_id, to_json(dict(fields)).decode())
        if (event := self._bucketed(fields)) is not None and db.execute(_MARK, {"of_event": event_id}).rowcount:
            self._place_latest(db.engine, event)  # its row is the bucket's, which no SQLite write follows

    def place_latest(self, engine: Engine, fields: Mapping[str, Any]) -> None:
        """Place an entry of a `latest.MACHINES` machine in the bucket, once the store's writer has appended it."""
        if (event := self._bucketed(fields)) is not None:
            self._place_latest(engine, event)

    def _bucketed(self, fields: Mapping[str, Any]) -> MachineEvent | None:
        """The event of an entry of a drawn `latest.MACHINES` machine, else None."""
        event = event_of(fields)
        if event is None or event.machine not in latest.MACHINES or event.machine not in self._drawn:
            return None
        return event

    def _place_latest(self, engine: Engine, event: MachineEvent) -> None:
        def place(before: dict | None) -> dict | None:
            placed = self._placer.place(before, event)
            if placed is None:
                return before
            agent = placed[2]
            return None if agent.get("gone") else agent  # a session that ended leaves no row

        latest.of(engine).swap(event.machine, event.task or event.run or "", place)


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
