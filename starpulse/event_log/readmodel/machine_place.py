"""Places a `machine:events` entry on its task's `machine_tasks` row, in the transaction that appends the entry."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import Connection, Engine, bindparam, delete, insert, or_, select, update

from starpulse.contracts.adapters import MachineEvent, TaskKeys
from starpulse.event_log import latest, machine_refs
from starpulse.event_log.events import STREAM
from starpulse.event_log.readmodel import card_fields, task_uuid
from starpulse.event_log.readmodel.machine_fold import Placer, agent_of, columns_of, event_of
from starpulse.event_log.readmodel.tables import machine_tasks
from starpulse.event_log.tables import event_outbox
from starpulse.machine_engine.model.state_roles import StateRoles

#: A placement's statements, built once: they run in the append's transaction, under the store's write lock, where
#: building them costs more than running them.
_NAMED = task_uuid.of(bindparam("task"))
_MARK = (
    update(event_outbox)
    .where(event_outbox.c.event_id == bindparam("of_event"), event_outbox.c.placed.is_not(True))
    .values(placed=True)
)
_REPLACED = delete(machine_tasks).where(
    machine_tasks.c.machine_id == bindparam("machine_id"),
    or_(machine_tasks.c.task_id == _NAMED, machine_tasks.c.run == bindparam("task")),
)
_PLACED = {
    True: insert(machine_tasks).values(
        machine_id=bindparam("machine_id"), state_id=bindparam("state_id"), subject_kind="task", task_id=_NAMED
    ),
    False: insert(machine_tasks).values(
        machine_id=bindparam("machine_id"), state_id=bindparam("state_id"), subject_kind="run", run=bindparam("task")
    ),
}
_LOADED = select(machine_tasks, machine_refs.key_of(machine_tasks.c.state_id).label("state")).where(
    machine_tasks.c.machine_id == machine_refs.id_of(bindparam("machine")),
    or_(machine_tasks.c.task_id == task_uuid.of(bindparam("task")), machine_tasks.c.run == bindparam("task")),
)


def save(db: Connection, machine: str, key: str, agent: Mapping[str, Any], *, task: bool) -> None:
    """Make `agent` the row `machine` holds for `key`, a task's (named by its UUID) when `task`, else a run's; an agent
    that is `gone` leaves none. The machine and its state must have rows."""
    refs = machine_refs.ids(db, machine, agent["state"])
    values = [
        {
            "task": key,
            "machine_id": refs.machine_id,
            "state_id": refs.state_id,
            "machine_version_id": refs.machine_version_id,
        }
        | columns_of(agent)
    ]
    db.execute(_REPLACED, values)
    if not agent.get("gone"):  # a session that ended leaves no row
        db.execute(_PLACED[task], values)


class MachinePlacer:
    """Gives each appended machine event its place on `machine_tasks` and its card's phase, for the `drawn` machines; a machine of
    `latest.MACHINES` is placed in the `latest` bucket instead.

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
        """Place the entry `event_id` just appended with `fields`, in `db`'s transaction, and mark its outbox row, so a
        replay of it places nothing. A resend that appends nothing never reaches it, so a trail step lands once."""
        if (event := event_of(fields)) is None or event.machine not in self._drawn:
            return
        if (task := event.task or event.run) is None:
            return
        if not db.execute(_MARK, {"of_event": event_id}).rowcount:
            return
        if event.machine in latest.MACHINES:  # its row is the bucket's, which no SQLite write follows
            self._place_latest(db.engine, event, task)
            return
        if (placed := self._placer.place(self._load(db, event.machine, task), event)) is None:
            return
        machine, key, agent = placed
        of_task = task_uuid.held(db, key)  # a run named like a held task still moves that task's row
        try:
            save(db, machine, key, agent, task=of_task)
        except machine_refs.UndeclaredState:
            if agent["state"] not in {state["id"] for state in self._drawn[machine]["states"]}:
                raise
            machine_refs.declare(db, machine, [agent["state"]])  # a state the machine is drawn with, not yet a row
            save(db, machine, key, agent, task=of_task)
        card_fields.restate_phase(db, {key}, self._drawn, self._roles)

    def place_latest(self, engine: Engine, fields: Mapping[str, Any]) -> None:
        """Place an entry of a `latest.MACHINES` machine in the bucket, once the store's writer has appended it."""
        if (event := event_of(fields)) is None or event.machine not in self._drawn:
            return
        if event.machine in latest.MACHINES and (task := event.task or event.run) is not None:
            self._place_latest(engine, event, task)

    def _place_latest(self, engine: Engine, event: MachineEvent, task: str) -> None:
        def place(before: dict | None) -> dict | None:
            placed = self._placer.place(before, event)
            if placed is None:
                return before
            agent = placed[2]
            return None if agent.get("gone") else agent  # a session that ended leaves no row

        latest.of(engine).swap(event.machine, task, place)

    @staticmethod
    def _load(db: Connection, machine: str, task: str) -> dict | None:
        """The agent a machine last placed the task as, or None when it has no row."""
        row = db.execute(_LOADED, {"machine": machine, "task": task}).first()
        return agent_of(machine, task, row) if row else None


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
