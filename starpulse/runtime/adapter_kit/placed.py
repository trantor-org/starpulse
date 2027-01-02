"""A read model over a temporary SQLite database, holding the tasks an adapter's `BoardTask` records place.

The adapter kit and the tests draw a `BoardFeed` from it: a record becomes the History Events the Board writer's files
become in a served board, and the append folds them into the rows the feed reads."""

import contextlib
import hashlib
import json
import os
import shutil
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp
from typing import TYPE_CHECKING, Any

from sqlalchemy import Engine, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import IntegrityError

from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.feed.keep import Keep
from starpulse.contracts.events.adapter_records import BoardTask
from starpulse.contracts.tasks import routing
from starpulse.contracts.tasks.classification import ALLOWED, SHAPE, from_labels, settled
from starpulse.contracts.tasks.keys import TaskKeys
from starpulse.contracts.values.state_values import Lane, Role
from starpulse.event_log.database.migrate import migrate
from starpulse.event_log.log import events as machine_events
from starpulse.event_log.log.event_log import EventLog, store_engine
from starpulse.event_log.machines import machine_refs
from starpulse.event_log.machines.held import forget
from starpulse.event_log.outbox import outbox
from starpulse.event_log.readmodel.machine.place import MachinePlacer, place_logged
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.readmodel.signals import FOLDED_ROWS
from starpulse.event_log.schema.stamps import utc
from starpulse.event_log.schema.tables import milestones
from starpulse.event_log.store import EventStore, NewEvent
from starpulse.event_log.store.board_tables import TASK_MACHINE, machine_active, machine_versions
from starpulse.event_log.store.state_rows import index as index_states
from starpulse.event_log.store.task_lists import TaskLists
from starpulse.event_log.tasks.start_criteria_block import block_criteria
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.machine_engine.model.board_lanes import DEFAULT_STATUSES, board_machine
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.runtime.collaborators.assembly import assemble, declared
from starpulse.runtime.config.loading import Config

if TYPE_CHECKING:
    from starpulse.board import NativeBoard

__all__ = ["Placed", "assembled"]

KIND = "task"
#: What `follow` wakes on: the rows a fold moves, and the outbox, where a machine event another process appended with no
#: writer of this placer's waits for `place_logged` and moves no row.
_WAKE = f"{FOLDED_ROWS}, {outbox.NEWEST}"
_ROUTED = ("impact", "urgency", "tier")


def placed_events(
    task: BoardTask, held: Mapping[str, Any] | None, roles: StateRoles, lists: TaskLists
) -> list[tuple[str, dict[str, Any]]]:
    """The Events that take the row `held` (None before the task's first Event) to the task `task` records."""
    shape = dict.fromkeys(SHAPE) | from_labels(task.labels)
    if shape["kind"] not in lists.keys("kind"):
        shape["kind"] = None
    typed = str(task.type or "").lower()
    columns: dict[str, Any] = {
        "title": task.title,
        "state": task.lane,
        "type": settled("type", typed if typed in lists.keys("type") else ""),
        "milestone": task.milestone,
        "description": task.description,
        "labels": list(task.labels),
        "dependencies": list(task.dependencies),
        "references": list(task.references),
        # A `BoardTask` carries the shape as labels, as a tracker files it: the readers take the fields they name.
        **shape,
        **{name: value if (value := getattr(task, name)) in ALLOWED[name] else None for name in ("model", "effort")},
    }
    # A `BoardTask` carries its Start Criteria as its description's block, as a tracker files them; none leaves the
    # field as an edit set it.
    if criteria := block_criteria(task.description)[0]:
        columns["start_criteria"] = criteria
    columns |= {
        name: value
        for name, value in routing.held({key: getattr(task, key) for key in _ROUTED}).items()
        if name in _ROUTED
    }
    if held is None:
        stamp = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"starpulse:placed:{task.id.upper()}")
        )  # the board stamps each task it creates
        events = [("TaskCreated", {**columns, "uuid": stamp, "assignee": task.assignee})]
    else:
        changes = {name: value for name, value in columns.items() if name != "state" and held[name] != value}
        events = [("FieldsEdited", {"changes": changes})] if changes else []
        key = roles.keyed(task.lane)
        if roles.keyed(held["state"]) != key:  # the row holds a lane's label, the record its id
            events.append(("Transitioned", {"from": held["state"], "to": task.lane, "state_key": key}))
        if held["archived_on"] is not None and task.settled != "archived":
            events.append(("Rehydrated", {}))
    events += _criteria(task, [] if held is None else held["criteria"])
    unarchived = held is None or held["archived_on"] is None
    if task.settled == "archived" and roles.keyed(task.lane) != roles.done and unarchived:  # Done takes no archive time
        events.append(("Archived", {}))
    return events


def _criteria(task: BoardTask, held: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    ticks = {n: criterion["checked"] for n, criterion in enumerate(held, 1) if criterion["kind"] == "ac"}
    events: list[tuple[str, dict[str, Any]]] = []
    for n, text in enumerate(task.acceptance_criteria, 1):
        if n not in ticks:
            events.append(("CriterionAdded", {"kind": "ac", "text": text}))
            ticks[n] = False
        if (checked := n <= len(task.acceptance_checked) and task.acceptance_checked[n - 1]) != ticks[n]:
            events.append(("CriterionChecked", {"kind": "ac", "n": n, "checked": checked}))
    return events


def _board_document(drawn: Mapping[str, Any], roles: StateRoles) -> dict[str, Any]:
    """The Board machine as a definition document: the drawn states with the role, label and retired names `roles` gives
    each, and each drawn event with its moves. A board that draws no final state gets `archived`, which an archive enters."""
    retired: dict[str, list[str]] = {}
    for alias, key in roles.aliases.items():
        retired.setdefault(key, []).append(alias)
    states: dict[str, Any] = {}
    for key in dict.fromkeys([*(state["id"] for state in drawn["states"]), *roles.roles]):
        role = roles.roles.get(key)
        body: dict[str, Any] = {"label": roles.labels.get(key, key)}
        if role in (Role.INITIAL, Role.FINAL):
            body[role] = True
        elif role:
            body["role"] = role
        if key in retired:
            body["aliases"] = retired[key]
        states[key] = body
    if not any(body.get("final") for body in states.values()):  # an archived task holds a final state
        states.setdefault(Lane.ARCHIVED, {"final": True, "label": "Archived"})
    events: dict[str, list[dict[str, str]]] = {}
    for move in drawn["transitions"]:
        events.setdefault(move["event"], []).append({"from": move["source"], "to": move["target"]})
    # a drawn machine flags each State it rests in as final, whatever role that State holds
    drawn_ends = {state["id"] for state in drawn["states"] if state.get("final")}
    rests = [key for key in states if key in drawn_ends or key in roles.rests]
    return {"name": TASK_MACHINE, "states": states, "events": events, "rests": rests}


def adopt_board(engine: Engine, drawn: Mapping[str, Any], roles: StateRoles) -> None:
    """Make the drawn Board machine the active version of the Board machine in the store of `engine`, unchecked: a drawn
    machine has the states and events the adapter placed tasks by, and need not be one a lifecycle could run. Its states
    are what the tasks the store folds point at."""
    document = _board_document(drawn, roles)
    digest = hashlib.sha256(json.dumps(document, sort_keys=True).encode()).hexdigest()
    now = utc(time.time())
    with contextlib.suppress(IntegrityError):  # another process of this store adopted it first
        _record_board(engine, document, digest, now)


def _record_board(engine: Engine, document: dict[str, Any], digest: str, now: datetime) -> None:
    with engine.begin() as db:
        held = db.execute(
            select(machine_versions.c.document, machine_versions.c.id)
            .join(machine_active, machine_active.c.machine_version_id == machine_versions.c.id)
            .where(machine_active.c.machine_id == machine_refs.id_of(TASK_MACHINE))
        ).first()
        if held is not None and held.document == document:
            return
        forget(db)
        mid = machine_refs.machine_id(db, TASK_MACHINE)
        version = db.execute(select(machine_versions.c.id).where(machine_versions.c.hash == digest)).scalar()
        if version is None:
            added = insert(machine_versions).values(hash=digest, machine_id=mid, document=document, created_on=now)
            version = db.execute(added.returning(machine_versions.c.id)).scalar_one()
        if held is None:
            db.execute(insert(machine_active).values(machine_id=mid, machine_version_id=version, activated_on=now))
        else:
            db.execute(
                update(machine_active)
                .where(machine_active.c.machine_id == mid)
                .values(machine_version_id=version, activated_on=now)
            )
        index_states(db, TASK_MACHINE, document["states"], {})


class Placed:
    """The Events and read model of one temporary database; `put` and `retract` place a record as the board's files would
    as rows, so a `BoardFeed` over `read_model` draws it."""

    def __init__(
        self,
        machines: Mapping[str, dict] | None = None,
        keys: TaskKeys | None = None,
        directory: Path | None = None,
        roles: StateRoles | None = None,
    ) -> None:
        """A temporary database, or `events.sqlite` in `directory` when a test shares its store with other readers."""
        kept = directory is not None
        directory = directory or _store_directory()
        url = f"sqlite:///{directory / 'events.sqlite'}"
        engine = store_engine(url)
        migrate(engine)  # the schema alone: no operator files to import, and `fold` folds its own records
        self.keys = keys
        self.log = EventLog(url, engine=engine)
        self.events = EventStore(self.log.engine)
        drawn = (machines or {}).get("board") or board_machine(DEFAULT_STATUSES)
        known = roles or (StateRoles.of_drawn(drawn) if machines else StateRoles.of_statuses(DEFAULT_STATUSES))
        self.roles = known
        adopt_board(self.log.engine, drawn, known)
        self._placer = MachinePlacer(machines or {}, keys, known)
        self.read_model = ReadModel(self.log.engine)
        #: Closes the log and removes the files: when the feed that reads the read model is collected, or on `close`.
        self.close = weakref.finalize(self.read_model, _discard, self.log, None if kept else directory)
        self.feed: BoardFeed | None = None
        self._folding = threading.RLock()
        self._appending = (
            threading.Lock()
        )  # a placer reads the History's head, then appends over it: two at once would race it

    def draw(self, **settings: Any) -> BoardFeed:
        """A `BoardFeed` over the read model, told of each fold; `settings` are its keyword arguments."""
        self.feed = BoardFeed(self.read_model, **settings)
        return self.feed

    def follow(self, stop: StopEvent) -> threading.Thread:
        """Tell the feed of each row change until `stop`: what a write instance's Board writer saves."""
        thread = threading.Thread(
            target=self.log.run_on_wake,
            args=(stop, self.fold, "the read model pass failed", _WAKE),
            name="placed-follow",
            daemon=True,
        )
        thread.start()
        return thread

    def put(self, task: BoardTask) -> None:
        """Place `task` where its record says: its lane, or settled, with its fields, at its `observed_at` when it has one. A task outside the adapter's keys is
        not placed."""
        if self.keys is not None and not self.keys.matches(task.id):
            return
        if task.milestone:  # the milestone a record names has the row its tasks fold to
            with self.log.engine.begin() as db:
                db.execute(
                    insert(milestones).on_conflict_do_nothing(),
                    {
                        "id": str(uuid.uuid7()),
                        "key": task.milestone,
                        "title": task.milestone,
                        "specs": [],
                        "adrs": [],
                        "at": 0.0,
                    },
                )
        with self._appending:
            held = self.events.row(KIND, task.id)
            if events := placed_events(task, held, self.roles, TaskLists(self.log.engine)):
                self.events.append(
                    KIND,
                    task.id,
                    held["version"] if held else 0,
                    [_new(kind, payload) for kind, payload in events],
                    at=task.observed_at,
                )
        if self.feed is not None:
            for alias in task.aliases:  # a scanned task names them: the read model holds them as `aliases`
                self.feed.alias(alias, task.id)
        self.fold()

    def retract(self, task_id: str) -> None:
        """Take `task_id` off the board, as a task whose file is gone leaves it."""
        with self._appending:
            held = self.events.row(KIND, task_id)
            if held and held["archived_on"] is None:
                self.events.append(KIND, task_id, held["version"], [_new("Archived", {})])
        self.fold()

    def append_machine_event(self, fields: Mapping[str, Any], event_id: str) -> None:
        """Append a machine event and place it in the same transaction, as a server's append does: a relay that takes
        the outbox row as soon as it commits would otherwise leave `catch_up` nothing to place."""
        entry = {**fields, "event_id": event_id}
        cursor = self.log.publish(
            machine_events.STREAM,
            entry,
            event_id=event_id,
            then=lambda db, _: self._placer.write(db, event_id, entry),
            atomic=True,
        )
        if cursor is None:
            raise RuntimeError(f"the log refused the machine event {event_id}")
        self.fold()

    def catch_up(self) -> None:
        """Place the machine events the log holds on their tasks, as the append writer of each process does."""
        with self._folding:
            place_logged(self.log.engine, self._placer)

    def fold(self) -> None:
        """Place the machine events appended and tell the feed's subscribers of the rows that changed."""
        with self._folding:
            self.catch_up()
            if self.feed is not None:
                self.feed.follow_read_model()


def _new(kind: str, payload: dict[str, Any]) -> NewEvent:
    # a placed record names no writer
    return NewEvent(type=kind, payload=payload, actor="adin", writer="operator", by="")


def _store_directory() -> Path:
    """A new store directory named for this process, once the stores of processes that are gone are removed: a SIGTERM
    or SIGKILL ends a process before its finalizer removes its store, which held RAM in a tmpfs `/tmp`."""
    directory = Path(mkdtemp(prefix=f"placed-{os.getpid()}-"))
    for store in directory.parent.glob("placed-*-*"):
        owner = store.name.split("-")[1]
        if owner.isdigit() and _gone(int(owner)):
            shutil.rmtree(store, ignore_errors=True)
    return directory


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:  # another user's live process
        pass
    return False


def _discard(log: EventLog, directory: Path | None) -> None:
    log.close()
    if directory is not None:
        shutil.rmtree(directory, ignore_errors=True)


def assembled(
    config: Config, base: Path, keeps: Callable[[], Sequence[Keep]] | None = None
) -> tuple[NativeBoard, BoardFeed, Placed]:
    """The board the config's `[board]` adapter builds and the feed that draws it from a temporary read model, as
    `starpulse serve` assembles them, with `keeps` for how long each view keeps a Done card."""
    board, machines, *_ = declared(config, base)
    placed = Placed(machines, board.keys)
    board, feed = assemble(config, base, keeps, placed.read_model)
    placed.feed = feed
    return board, feed, placed
