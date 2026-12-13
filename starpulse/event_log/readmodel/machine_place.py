"""Places a `machine:events` entry on its task's `machine_tasks` row, in the transaction that appends the entry."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import Connection, Engine, bindparam, delete, insert, select

from starpulse.contracts.adapters import TaskKeys
from starpulse.event_log.events import STREAM
from starpulse.event_log.readmodel import card_fields, task_uuid
from starpulse.event_log.readmodel.machine_fold import Placer, agent_of, columns_of, event_of
from starpulse.event_log.readmodel.tables import machine_tasks
from starpulse.event_log.tables import event_outbox
from starpulse.machine_engine.model.state_roles import StateRoles

#: A placement's statements, built once: they run in the append's transaction, under the store's write lock, where
#: building them costs more than running them.
_NAMED = task_uuid.of(bindparam("task"))
_ENTRY = select(event_outbox.c.seq).where(event_outbox.c.event_id == bindparam("event_id"))
_OF_TASK = (machine_tasks.c.machine == bindparam("machine"), machine_tasks.c.task_id == _NAMED)
_HELD = select(machine_tasks).where(*_OF_TASK)
_DROP = delete(machine_tasks).where(*_OF_TASK)
_ADD = insert(machine_tasks).values(task_id=_NAMED)


class MachinePlacer:
    """Gives each appended machine event its place on `machine_tasks` and its card's phase, for the `drawn` machines.

    No fold follows an append: a placement that fails leaves its event appended and its row as it was, and the task's
    next event places from that row.
    """

    def __init__(
        self, drawn: Mapping[str, dict], keys: TaskKeys | None = None, roles: StateRoles | None = None
    ) -> None:
        self._drawn = drawn
        self._roles = roles or (StateRoles.of_drawn(drawn["board"]) if "board" in drawn else None)
        self._placer = Placer(drawn, keys)

    def write(self, db: Connection, event_id: str, fields: Mapping[str, Any]) -> None:
        """Place the entry `event_id` just appended with `fields`, in `db`'s transaction. A resend that appends nothing
        never reaches it, so a trail step lands once."""
        if (event := event_of(fields)) is None:
            return
        entry = db.execute(_ENTRY, {"event_id": event_id}).scalar()
        task = event.task or event.run
        if entry is None or task is None:
            return
        before, seq = self._load(db, event.machine, task)
        if entry <= seq or (placed := self._placer.place(before, event)) is None:
            return
        machine, key, agent = placed
        values = [{"machine": machine, "seq": entry, "task": key} | columns_of(agent)]
        db.execute(_DROP, values)
        if not agent.get("gone"):  # a session that ended leaves no row
            db.execute(_ADD, values)
        card_fields.restate_phase(db, {key}, self._drawn, self._roles)

    @staticmethod
    def _load(db: Connection, machine: str, task: str) -> tuple[dict | None, int]:
        """The agent a machine last placed the task as and the entry that placed it, or (None, 0) when it has no row."""
        row = db.execute(_HELD, {"machine": machine, "task": task}).first()
        return (agent_of(machine, task, row), row.seq) if row else (None, 0)


def place_logged(engine: Engine, placer: MachinePlacer) -> None:
    """Place every `machine:events` entry the log holds, in log order, on the rows that have not placed it: for a store
    whose appends ran no writer of `placer`'s."""
    with engine.begin() as db:
        entries = db.execute(
            select(event_outbox.c.event_id, event_outbox.c.fields)
            .where(event_outbox.c.stream == STREAM)
            .order_by(event_outbox.c.seq)
        ).all()
        for event_id, fields in entries:
            placer.write(db, event_id, fields)
