"""The projector: folds Task Events into the read model and remembers how far it got."""

import time
from collections.abc import Callable, Collection, Mapping, Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, Engine, bindparam, delete, insert, select

from starpulse.contracts.adapters import TaskKeys
from starpulse.event_log import readers
from starpulse.event_log.checkpoints import Checkpoints
from starpulse.event_log.readmodel import card_fields, rows, task_uuid
from starpulse.event_log.readmodel.fold import Row, fold_into
from starpulse.event_log.readmodel.machine_fold import Placer, agent_of, columns_of, event_of
from starpulse.event_log.readmodel.tables import machine_tasks, tasks
from starpulse.event_log.store import EventStore
from starpulse.event_log.store.board_tables import TASK_MACHINE
from starpulse.event_log.store.state_rows import state_index
from starpulse.machine_engine.model.state_roles import StateRoles

if TYPE_CHECKING:
    from starpulse.event_log.event_log import Entry, EventLog
    from starpulse.event_log.reader import Reader
    from starpulse.event_log.wake import StopEvent
lazy from starpulse.event_log.events import STREAM

CHECKPOINT = "read-model:tasks"
#: The checkpoint an earlier release kept the machine fold's position under; the fold is a consumer of the events stream now.
MACHINE_CHECKPOINT = "read-model:machine-tasks"
BATCH = 500
#: How long a pass over every task leaves the write lock free between batches: longer than SQLite's longest busy-retry
#: sleep, so a waiting writer takes it. With no gap, a writer retrying on a timer meets the next batch every time.
YIELD = 0.2


class Projector:
    """Folds Task History into `tasks` and, given the log and the machines the page draws, `machine:events`
    into `machine_tasks`. Only the Board child builds one with a log."""

    def __init__(
        self,
        engine: Engine,
        store: EventStore,
        *,
        log: EventLog | None = None,
        drawn: Mapping[str, dict] | None = None,
        keys: TaskKeys | None = None,
        roles: StateRoles | None = None,
    ) -> None:
        self._engine = engine
        self._store = store
        self._log = log
        self._keys = keys
        self._drawn = drawn
        #: The roles a card's phase and open-dependency count read: the board's own, unless given. None with no board drawn.
        self._roles = roles or (StateRoles.of_drawn(drawn["board"]) if drawn and "board" in drawn else None)
        self._checkpoints = Checkpoints(engine)
        self._reader: Reader | None = None

    def catch_up(self) -> int:
        """Fold every Task Event and machine event appended since the last checkpoints; the number of Task Events folded."""
        folded = self.fold_tasks()
        self.fold_machines()
        return folded

    def fold_tasks(self) -> int:
        """Fold every Task Event appended since the last checkpoint; the number folded, so a new Task's row waits for
        no machine fold.

        Each batch commits its rows and the checkpoint together, so a stop between batches resumes at the next Event
        and a stop inside one folds nothing.
        """
        return self._fold_tasks()

    def rebuild(self, tasks: Collection[str]) -> list[str]:
        """Replay: replace each named Task's row with one folded from its whole History; the Tasks replaced.

        The one fold that starts from a Task's first Event, run only by `starpulse replay` for an operator. It reads and
        saves under the write lock, so no Event folds between the two, and it touches no checkpoint and no other Task.
        """
        held: dict[str, tuple[Row | None, int]] = {}
        with self._engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            states = state_index(db, TASK_MACHINE)
            for task in tasks:
                fold_into(self._store.read_in(db, "task", task), held, lambda _: (None, 0), states=states)
            rows.save_all(db, held, replaced=held)
            replaced = _keys(held)
            self._restate(db, replaced)
        return sorted(replaced)

    def restate_all(self) -> None:
        """Restate every task's card fields: what a store folded before they were kept holds none until its task changes.

        Each batch commits on its own and the lock is left free between them, so a live writer waits one batch for it, never
        the whole store's restate past its busy wait. A restate rereads the rows it derives from, so a fold between batches loses nothing.
        """
        with self._engine.connect() as db:
            ids = list(db.execute(select(tasks.c.id)).scalars())
        for start in range(0, len(ids), BATCH):
            if start:
                time.sleep(YIELD)
            with self._engine.begin() as db:
                db.exec_driver_sql("BEGIN IMMEDIATE")
                self._restate(db, ids[start : start + BATCH])

    def _restate(self, db: Connection, folded: Collection[str]) -> None:
        card_fields.restate_phase(db, folded, self._drawn, self._roles)

    def _fold_tasks(self) -> int:
        """Fold every Task Event past the checkpoint, a batch at a time; the number folded."""
        position, _ = self._checkpoints.load(CHECKPOINT)
        position = position or 0
        folded = 0
        while batch := self._store.read_after("task", position, BATCH):
            folded_rows: dict[str, tuple[Row | None, int]] = {}
            with self._engine.begin() as db:
                db.exec_driver_sql(
                    "BEGIN IMMEDIATE"
                )  # a second folder waits here, so the comparison below holds through the write
                if (self._checkpoints.load(CHECKPOINT, conn=db)[0] or 0) != position:
                    break  # another folder took this batch: the next pass folds from its cursor
                keys = self._store.keys_of(db, {event.subject_id for event in batch})
                stored: set[int] = set()  # the positions the loaded rows hold: a row still at one folded nothing here

                def load(task: str, stored: set[int] = stored) -> tuple[Row | None, int]:
                    found = rows.load_at(db, task, with_comments=False)
                    stored.add(found[1])
                    return found

                listed = fold_into(batch, folded_rows, load, keys, states=state_index(db, TASK_MACHINE))
                # a write saves its row beside its Events, so rewriting it here would only hold the lock longer
                changed = {task: held for task, held in folded_rows.items() if held[1] not in stored}
                rows.save_all(db, changed, replaced=listed)
                self._restate(db, _keys(changed))
                position = batch[-1].position
                self._checkpoints.save(CHECKPOINT, position, conn=db)
            folded += len(batch)
        return folded

    def fold_machines(self) -> None:
        """Fold every `machine:events` entry the projector's reader has been given into `machine_tasks`, a batch at a time."""
        if self._follows_machines():
            self._machine_reader().catch_up_batches(self._fold_machine_batch)

    def follow_machines(self, stop: StopEvent) -> None:
        """Fold each `machine:events` entry as it arrives, until `stop`."""
        if self._follows_machines():
            self._machine_reader().run_batches(self._fold_machine_batch, stop)

    def _follows_machines(self) -> bool:
        """Whether this projector draws machines and its log has the events stream to read them from."""
        return self._log is not None and self._log.stream is not None and self._drawn is not None

    def _machine_reader(self) -> Reader:
        assert self._log is not None
        if self._reader is None:
            self._reader = self._log.read(readers.PROJECTOR, [STREAM])
        return self._reader

    def _fold_machine_batch(self, batch: Sequence[Entry]) -> None:
        """Place and save one batch in one transaction; the reader acks it once this returns."""
        placed: dict[tuple[str, str], tuple[dict, int]] = {}
        with self._engine.begin() as db:
            self._place(
                [(entry.id, entry.fields) for entry in batch], placed, lambda *key: self._load_machine(db, *key)
            )
            self._save_machines(db, placed)
            card_fields.restate_phase(db, {task for _, task in placed}, self._drawn, self._roles)

    def place_through(self, db: Connection, fields: Mapping[str, Any], through: int) -> None:
        """Place the `machine:events` entry `through`, whose `fields` an ingest appends in the transaction `db`, on its
        task's (or run's) row and on its card's phase, so a card's phase never waits on the fold. An append holds the
        write lock; a resend that appends nothing holds a snapshot SQLite refuses to write over once another commits, so
        a row is never saved from a stale read. The row's `seq` makes the fold skip the entry when it arrives; an entry
        of that task another writer appended just before and the fold has not reached is left out of the trail, as the
        fold skips what is at or before the row's `seq`. Nothing for a projector built with no machines.
        """
        if self._drawn is None:
            return
        placed: dict[tuple[str, str], tuple[dict, int]] = {}
        self._place([(through, fields)], placed, lambda *at: self._load_machine(db, *at))
        self._save_machines(db, placed)
        card_fields.restate_phase(db, {task for _, task in placed}, self._drawn, self._roles)

    @cached_property
    def _placer(self) -> Placer:
        # Built at the first machine event, so a projector that folds none never builds its machines' tables.
        assert self._drawn is not None  # fold_machines returns before any event without them
        return Placer(self._drawn, self._keys)

    def _place(
        self,
        batch: Sequence[tuple[int, Mapping[str, Any]]],
        touched: dict[tuple[str, str], tuple[dict, int]],
        load: Callable[..., tuple[dict | None, int]],
    ) -> None:
        """Place each machine event on its task in `touched`, the batch's later events seeing the earlier ones. `load`
        gives a task's agent and entry when `touched` lacks it.

        A row remembers the entry it last folded (`seq`): an entry at or before it was folded already, so a stream read
        again (a second reader, a checkpoint reset) leaves each trail step once.
        """
        for entry_id, fields in batch:
            event = event_of(fields)
            if event is None:
                continue
            key = (event.machine, event.task or event.run or "")
            before, seq = touched[key] if key in touched else load(*key)
            if entry_id <= seq:
                continue
            placed = self._placer.place(before, event)
            if placed is not None:
                flow, task, agent = placed
                touched[flow, task] = (agent, entry_id)

    @staticmethod
    def _save_machines(db: Connection, placed: Mapping[tuple[str, str], tuple[dict, int]]) -> None:
        """Save each placed task's row once."""
        if not placed:
            return
        values = [
            {"machine": flow, "seq": seq, "task": task} | columns_of(agent)
            for (flow, task), (agent, seq) in placed.items()
        ]
        named = task_uuid.of(bindparam("task"))
        db.execute(
            delete(machine_tasks).where(
                machine_tasks.c.machine == bindparam("machine"), machine_tasks.c.task_id == named
            ),
            values,
        )
        kept = [value for value, (agent, _) in zip(values, placed.values(), strict=True) if not agent.get("gone")]
        if kept:
            db.execute(insert(machine_tasks).values(task_id=named), kept)

    @staticmethod
    def _load_machine(db: Connection, machine: str, task: str) -> tuple[dict | None, int]:
        """The agent a machine last placed the task as and the entry that placed it, or (None, 0) when it has no row."""
        row = db.execute(
            select(machine_tasks).where(
                machine_tasks.c.machine == machine, machine_tasks.c.task_id == task_uuid.of(task)
            )
        ).first()
        return (agent_of(machine, task, row), row.seq) if row else (None, 0)


def _keys(held: Mapping[str, tuple[Row | None, int]]) -> list[str]:
    return [row["id"] if row else stream for stream, (row, _) in held.items()]
