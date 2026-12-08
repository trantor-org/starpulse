"""The projector: folds Task Events into the read model and remembers how far it got."""

import time
from collections.abc import Callable, Collection, Mapping, Sequence
from functools import cached_property
from typing import TYPE_CHECKING

from sqlalchemy import Connection, Engine, String, bindparam, delete, insert, or_, select, type_coerce

from starpulse.contracts.adapters import TaskKeys
from starpulse.event_log.checkpoints import Checkpoints
from starpulse.event_log.readmodel import card_fields, rows, task_uuid
from starpulse.event_log.readmodel.fold import Row, fold_into
from starpulse.event_log.readmodel.machine_fold import Placer, agent_of, columns_of, event_of
from starpulse.event_log.readmodel.search_row import SearchIndex, index_row
from starpulse.event_log.readmodel.tables import machine_tasks, tasks
from starpulse.event_log.store import EventStore
from starpulse.event_log.store.board_tables import TASK_MACHINE
from starpulse.event_log.store.state_rows import state_index
from starpulse.event_log.tables import events
from starpulse.machine_engine.model.state_roles import StateRoles

if TYPE_CHECKING:
    from starpulse.event_log.event_log import EventLog, Tail
lazy from starpulse.event_log.events import STREAM

CHECKPOINT = "read-model:tasks"
#: How far the projector has folded `machine:events` into `machine_tasks`; it commits with each batch's rows.
MACHINE_CHECKPOINT = "read-model:machine-tasks"
#: How far the search index holds the read model, apart from `CHECKPOINT`: any process may fold a row, and only the one
#: holding the index writes its search row. The name carries the lane rule, so a rule change reindexes every row.
SEARCH_CHECKPOINT = "read-model:search-comments"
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
        search: SearchIndex | None = None,
        *,
        log: EventLog | None = None,
        drawn: Mapping[str, dict] | None = None,
        keys: TaskKeys | None = None,
        roles: StateRoles | None = None,
    ) -> None:
        self._engine = engine
        self._store = store
        self._search = search
        self._log = log
        self._keys = keys
        self._drawn = drawn
        #: The roles a card's phase and open-dependency count read: the board's own, unless given. None with no board drawn.
        self._roles = roles or (StateRoles.of_drawn(drawn["board"]) if drawn and "board" in drawn else None)
        self._checkpoints = Checkpoints(engine)

    def catch_up(self) -> int:
        """Fold every Task Event and machine event appended since the last checkpoints and index the rows for search; the
        number of Task Events folded."""
        folded = self.fold_tasks()
        self.fold_machines()
        self.index()
        return folded

    def fold_tasks(self) -> int:
        """Fold every Task Event appended since the last checkpoint; the number folded, so a new Task's row waits for
        no machine fold or search index.

        Each batch commits its rows and the checkpoint together, so a stop between batches resumes at the next Event
        and a stop inside one folds nothing.
        """
        return self._fold_tasks()

    def index(self) -> None:
        """Make the search index hold every row folded since it last did; nothing without a search index."""
        if self._search is not None:
            self._index_changed()

    def rebuild(self, tasks: Collection[str]) -> list[str]:
        """Replay: replace each named Task's row with one folded from its whole History; the Tasks replaced.

        The one fold that starts from a Task's first Event, run only by `starpulse replay` for an operator. It reads and
        saves under the write lock, so no Event folds between the two, and it touches no checkpoint and no other Task. Given a
        search index, it reindexes each replaced row in the same transaction.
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
            if self._search is not None:  # a replayed row folds to no later position, so the search checkpoint skips it
                for row, _ in held.values():
                    if row is not None:
                        index_row(self._search, db, row, states)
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

    def _tail(self, after: int) -> Tail:
        from starpulse.event_log.event_log import Tail  # noqa: PLC0415 - the log's stack loads when a log opens

        return Tail(self._log, STREAM, after=after, batch=BATCH)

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
        """Fold every `machine:events` entry past the machine checkpoint into `machine_tasks`, a batch at a time."""
        if self._log is None or self._drawn is None:
            return
        position, _ = self._checkpoints.load(MACHINE_CHECKPOINT)
        tail = self._tail(position or 0)
        while batch := tail.poll_json():
            placed: dict[tuple[str, str], tuple[dict, int]] = {}
            with self._engine.begin() as db:
                self._place(batch, placed, lambda *key: self._load_machine(db, *key))
                self._save_machines(db, placed)
                card_fields.restate_phase(db, {task for _, task in placed}, self._drawn, self._roles)
                self._checkpoints.save(MACHINE_CHECKPOINT, batch[-1][0], conn=db)

    def place_through(self, db: Connection, machine: str, key: str, through: int) -> None:
        """Place on its row, and on its card's phase, each `machine:events` entry of one task (or run) `key` that the fold
        has not, through entry `through`: what an ingest saves in the transaction that appends `through`, so a card's phase
        never waits on the fold. `db` is that transaction. An append holds the write lock; a resend that appends nothing holds
        a snapshot SQLite refuses to write over once another commits, so a row is never saved from a stale read. The fold's
        checkpoint stays put and the row's `seq` makes it skip what is placed here.

        The entries before `through` that the fold has not reached place first, so a step another writer appended is not
        left out of the trail by one placed ahead of it. Nothing for a projector built with no machines.
        """
        if self._drawn is None:
            return
        fields = events.c.fields
        position, _ = self._checkpoints.load(MACHINE_CHECKPOINT, conn=db)
        _, seq = self._load_machine(db, machine, key)
        unplaced = select(events.c.id, type_coerce(fields, String).label("fields")).where(
            events.c.stream == STREAM,
            events.c.id > max(position or 0, seq),
            events.c.id <= through,
            fields["machine"].as_string() == machine,
            or_(fields["task"].as_string() == key, fields["run"].as_string() == key),
        )
        placed: dict[tuple[str, str], tuple[dict, int]] = {}
        self._place(
            [(row.id, row.fields) for row in db.execute(unplaced.order_by(events.c.id))],
            placed,
            lambda *at: self._load_machine(db, *at),
        )
        self._save_machines(db, placed)
        card_fields.restate_phase(db, {task for _, task in placed}, self._drawn, self._roles)

    @cached_property
    def _placer(self) -> Placer:
        # Built at the first machine event, so a projector that folds none never builds its machines' tables.
        assert self._drawn is not None  # fold_machines returns before any event without them
        return Placer(self._drawn, self._keys)

    def _place(
        self,
        batch: Sequence[tuple[int, str]],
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
        db.execute(insert(machine_tasks).values(task_id=named), values)

    @staticmethod
    def _load_machine(db: Connection, machine: str, task: str) -> tuple[dict | None, int]:
        """The agent a machine last placed the task as and the entry that placed it, or (None, 0) when it has no row."""
        row = db.execute(
            select(machine_tasks).where(
                machine_tasks.c.machine == machine, machine_tasks.c.task_id == task_uuid.of(task)
            )
        ).first()
        return (agent_of(machine, task, row), row.seq) if row else (None, 0)

    def _index_changed(self) -> None:
        """Make the search index hold every row folded since it last did, by whichever process folded it."""
        position, _ = self._checkpoints.load(SEARCH_CHECKPOINT)
        while batch := self._read_after(position or 0):
            position = batch[-1][1]
            with self._engine.begin() as db:
                states = state_index(db, TASK_MACHINE)
                for row, _ in batch:
                    index_row(self._search, db, row, states)
                self._checkpoints.save(SEARCH_CHECKPOINT, position, conn=db)

    def _read_after(self, position: int) -> list[tuple[dict, int]]:
        with self._engine.connect() as db:
            return rows.after(db, position, BATCH)


def _keys(held: Mapping[str, tuple[Row | None, int]]) -> list[str]:
    return [row["id"] if row else stream for stream, (row, _) in held.items()]
