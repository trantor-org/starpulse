"""The native board's writes as Events: each write folds what it changes onto the Task's row (D2).

A write reads its base from the row, folds the Events that take it to the state the write would render onto it, with a
compare-and-swap on the row's version it read. A write that fails or loses the swap writes nothing; a Task with no row
refuses every write."""

import contextlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from starpulse.board.model import lane_writes
from starpulse.board.model.acceptance import evidence_of, proof_of
from starpulse.board.model.cells import keyed
from starpulse.board.model.judge import move_plan, park_plan, reopen_plan
from starpulse.board.model.task_fields import RECORD_FIELDS as _OWN
from starpulse.board.model.writes import (
    OPERATOR,
    TASK_ACTOR,
    LaneRequest,
    Written,
    answer_task,
    awaited,
    chain_depth,
    checked_request,
    hand,
    lane_request,
    moving_event,
    park_request,
    request_settled,
    task_asked,
    wait_refusal,
)
from starpulse.contracts.requests.writer import writer
from starpulse.contracts.tasks import routing
from starpulse.contracts.tasks.classification import SHAPE, settled
from starpulse.event_log.database.pinned import writing
from starpulse.event_log.machines import held as held_reads
from starpulse.event_log.readmodel import rows
from starpulse.event_log.readmodel.fold import Row
from starpulse.event_log.readmodel.write_through import RowWriter
from starpulse.event_log.state.validation_profile import kept_profile
from starpulse.event_log.store import EventStore, InvalidPayload, NewEvent, StaleVersion

if TYPE_CHECKING:
    from starpulse.event_log.writer.writes import EditTask
    from starpulse.machine_engine.model.state_roles import StateRoles


WRITER = "native-board"
KIND = "task"

_LISTS = (
    "labels",
    "dependencies",
    "references",
    "documentation",
    "modifiedFiles",
    "startCriteria",
    "dependencyNeeds",
    "aliases",
)
_MAPS = ("actorMemory", "dependencyKinds")
#: The record's criteria lists, by the kind the fold keeps them under.
_KINDS = {"ac": "acceptanceCriteria", "dod": "definitionOfDone"}

Record = Mapping[str, Any]
Event = tuple[str, dict[str, Any]]
#: What the validation profile refuses of the fields a write sends over the ones the task holds, which a create gives
#: none of: the violations, and those in words.
ProfileJudge = Callable[[Mapping[str, Any], Mapping[str, Any] | None], tuple[list[dict[str, Any]], str]]


def _criteria(record: Record) -> dict[str, list[dict[str, Any]]]:
    return {kind: list(record.get(key) or []) for kind, key in _KINDS.items()}


def _evidence(criterion: Mapping[str, Any]) -> dict[str, str]:
    """The `evidence` a criterion row or `CriterionChecked` holds of the criterion: what met it, as JSON text."""
    return {key: json.dumps(value) for key, value in evidence_of(criterion).items()}


def _fold_criteria(record: Record) -> list[dict[str, Any]]:
    """The record's criteria as the fold keeps them, `ac` before `dod`."""
    rows = []
    for kind, items in _criteria(record).items():
        for item in items:
            rows.append(
                {
                    "kind": kind,
                    "n": item["n"],
                    "text": item["text"],
                    "checked": bool(item.get("checked")),
                    "evidence": "",
                }
                | proof_of(item)
                | _evidence(item)
            )
    return rows


def _comments(record: Record) -> list[Mapping[str, Any]]:
    return list(record.get("comments") or [])


def seed(record: Record, at: float) -> dict[str, Any]:
    """What a Task's first Event holds: every column the record shows."""
    seed: dict[str, Any] = {}
    for key, name in _OWN.items():
        seed[name] = _column(record, key)
    seed |= routing.held(record)
    seed["assignee"] = record.get("assignee") or ""
    seed["criteria"] = _fold_criteria(record)
    seed["comments"] = [
        {"at": at, "actor": item.get("author", ""), "text": item.get("text", ""), "created": item.get("created", "")}
        for item in _comments(record)
    ]
    return seed


def _column(record: Record, key: str) -> Any:
    value = record.get(key)
    if key in _LISTS:
        return list(value or [])
    if key in _MAPS:
        return dict(value or {})
    if key in ("ask", "stuck"):
        return dict(value) if value else None
    if key in ("type", "priority"):
        return settled(key, value)  # a blank type and an unknown priority are written as what they read as
    return value if key in SHAPE or key in ("risks", "lensNotes") else value or ""  # no list stays null, never ""


def _request_events() -> list[Event]:
    """The `LaneRequested` of the request the write is made for and the `LaneRequestSettled` of the one it answers."""
    events: list[Event] = []
    if request := lane_request():
        payload = {"kind": request.kind, "by": request.by, "reason": request.reason}
        events.append(("LaneRequested", payload | ({"lane": request.lane} if request.lane else {})))
    if (version := request_settled()) is not None:
        events.append(("LaneRequestSettled", {"request": version}))
    return events


class Refused(Exception):
    """A write whose Events its Task's History could not take: nothing is written."""


#: The task of the recorded write under way.
_write: ContextVar[str | None] = ContextVar("task_write", default=None)


def _queries(reads: bool) -> dict[str, str] | None:
    """The queries of a write that `reads` its task's card or etag, None for one that reads neither."""
    if not reads:
        return None
    from starpulse.board.model.feed.summaries import WRITER_QUERIES  # noqa: PLC0415 -- loading a native board loads no pydantic

    return WRITER_QUERIES


def _comment_by_writer(engine: Engine, task: str, texts: Sequence[str], actor: str) -> bool | None:
    """Whether the store's writer added `texts` to `task`'s comments; None when no writer holds the store."""
    from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic
    from starpulse.event_log.writer.writes import CommentTask  # noqa: PLC0415 -- same

    if not client.routes(engine.url.database):
        return None
    card = task_asked()
    write = CommentTask(
        task=task,
        texts=list(texts),
        actor=actor,
        by=writer(),
        depth=str(chain_depth() or ""),
        card=card,
        queries=_queries(card is not None),
    )
    sent = client.send(engine.url.database, write)
    if not isinstance(sent, dict):
        return sent
    answer_task(sent["card"])
    return True


class TaskHistory:
    """Appends a board write's Events once the log's engine is known; before that, a write records nothing."""

    def __init__(self, key_of: Callable[[object], str | None] = keyed) -> None:
        #: The key of the State a status names.
        self.key_of = key_of
        self._store: EventStore | None = None
        self._engine: Engine | None = None
        self._writer = RowWriter()
        self._board: Callable[[], dict[str, Any]] | None = None

    def judged_by(self, board: Callable[[], dict[str, Any]]) -> None:
        """Give the lanes, statuses and rules (`board`) a store's writer judges a stored task's write under."""
        self._board = board

    def attach(
        self, engine: Engine, *, drawn: Mapping[str, dict] | None = None, roles: StateRoles | None = None
    ) -> None:
        """Append to `engine`'s History. Given the `drawn` machines, a write also saves the card
        fields of the row it writes, with its Events, finding the Board's lanes by `roles`."""
        self._store, self._engine, self._writer = EventStore(engine), engine, RowWriter(drawn, roles)

    def restate_phase(self, db: Connection, key: str) -> None:
        """Set the card fields of the task `key` from the machine rows it holds, in `db`'s transaction."""
        self._writer.restate(db, key)

    def recorded(self, write: Callable[..., Written]) -> Callable[..., Written]:
        """`write` (a verb taking a task id first) as a write of that task's History: a write whose append fails or loses
        its swap is not ok, and the task's own edit carries the requests it was made for."""

        def run(task: str, *args: Any, **kwargs: Any) -> Written:
            token = _write.set(task)
            try:
                return write(task, *args, **kwargs)
            except Refused as refused:
                return Written(False, str(refused))
            except StaleVersion:
                return Written(False, f"{task}: its History changed while it was written", transient=True)
            finally:
                _write.reset(token)

        return run

    @property
    def engine(self) -> Engine | None:
        """The store's engine; None before the History is attached."""
        return self._engine

    def routed(self) -> bool:
        """Whether this process's task writes go to the store's writer."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic

        return self._engine is not None and self._board is not None and client.routes(self._engine.url.database)

    def writing(self) -> AbstractContextManager[Any]:
        """A block whose History writes on this thread land in one write transaction (`pinned.writing`); none before the
        History is attached, and none in a process whose writes the store's writer makes, which would wait on the lock."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic

        if self._engine is None or client.routes(self._engine.url.database):
            return contextlib.nullcontext()
        return writing(self._engine)

    def remembered(self, memories: Mapping[str, Mapping[str, Any]], actor: str) -> set[str]:
        """Append to each task's History a `FieldsEdited` of its `actor_memory` and save the row's memory with it, each task in
        a write transaction of its own, so the write lock is held for one task's statements and for no read of its row; the
        heads are read before. The tasks left out, which the caller writes one at a time: a task with no row, one whose row
        moved since its head was read, and, when a write fails, it and every task after it."""
        store, engine = self._store, self._engine
        if store is None or engine is None:
            return set(memories)
        if (left := self._remembered_by_writer(engine, memories, actor)) is not None:
            return left
        try:
            with engine.connect() as db:
                heads = {task: rows.head(db, task) for task in memories}
        except OSError, SQLAlchemyError:
            return set(memories)
        left = set(memories)
        for task, memory in memories.items():
            if (standing := heads[task]) is None:
                continue
            try:
                new = self._new("FieldsEdited", {"changes": {"actor_memory": dict(memory)}}, actor)
                store.check([new])
                with engine.begin() as db:
                    db.exec_driver_sql("BEGIN IMMEDIATE")
                    (event,) = store.append(
                        KIND, task, standing[1], [new], connection=db, fold=False, standing=standing
                    )
                    rows.set_memory(db, event.subject_id, memory, event.at, event.by, event.position)
            except StaleVersion:
                continue
            except OSError, SQLAlchemyError, InvalidPayload:
                break
            left.discard(task)
        return left

    def _remembered_by_writer(
        self, engine: Engine, memories: Mapping[str, Mapping[str, Any]], actor: str
    ) -> set[str] | None:
        """`remembered` made by the store's writer, one write per task; None when no writer holds the store."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic
        from starpulse.event_log.writer.writes import RememberTask  # noqa: PLC0415 -- same

        if not client.routes(engine.url.database):
            return None
        left = set(memories)
        for task, memory in memories.items():
            try:
                new = self._new("FieldsEdited", {"changes": {"actor_memory": dict(memory)}}, actor)
                EventStore.check([new])
                kept = client.send(
                    engine.url.database,
                    RememberTask(
                        task=task,
                        memory=cast("dict[str, Any]", new.payload["changes"])["actor_memory"],
                        actor=actor,
                        by=writer(),
                        depth=str(chain_depth() or ""),
                    ),
                )
            except OSError, SQLAlchemyError, InvalidPayload, client.WriteFailed, client.WriteOutcomeUnknown:
                break
            if kept is None:
                if left == set(memories):
                    return None
                break  # the writer went away: the caller writes the rest, never a task already saved
            if kept:
                left.discard(task)
        if left != set(memories):
            held_reads.drop(engine)
        return left

    def commented(
        self, task: str, texts: Sequence[str], actor: str, takes: Callable[[Mapping[str, Any]], bool]
    ) -> Written | None:
        """Append a `CommentAdded` of each of `texts` to `task`'s History and add them to its row's comments, under one
        write lock that reads nothing else of the task. None when `takes` refuses the row found, no row is stored or the
        History is not attached: nothing is written."""
        store, engine = self._store, self._engine
        if store is None or engine is None:
            return None
        if (sent := _comment_by_writer(engine, task, texts, actor)) is not None:
            if not sent:
                return None
            return Written(True, f"Updated task {task}")
        try:
            with writing(engine) as db:  # joins the write of a batch on this thread, else a transaction of its own
                if (row := rows.standing(db, task)) is None or not takes(row):
                    return None
                new = [self._new("CommentAdded", {"text": text}, actor) for text in texts]
                appended = store.append(KIND, task, row["version"], new, connection=db, fold=False)
                self._writer.write_comments(db, appended)
        except (OSError, SQLAlchemyError, InvalidPayload) as error:
            return Written(False, f"{task}: its History could not be appended to: {error}")
        return Written(True, f"Updated task {task}")

    def imported(self, task: str, record: Record, archived: bool) -> bool:
        """Give `task` without History its `TaskImported` of `record`, and an `Archived` when it has left the lanes; whether it got them."""
        store = self._store
        if store is None or store.head(KIND, task):
            return False
        events = [self._new("TaskImported", seed(record, 0.0), OPERATOR)]
        if archived:
            events.append(self._new("Archived", {}, OPERATOR))
        self._saved(task, 0, [replace(event, by="") for event in events])  # an import names no writer
        return True

    def settle(self, task: str, archived: bool) -> bool:
        """Append an `Archived`, or a `Rehydrated`, to `task`'s History when it replays the other way; whether it did."""
        row = self._row(task)
        if row is None or (row["archived_on"] is not None) == archived:
            return False
        self._saved(task, row["version"], [self._new("Archived" if archived else "Rehydrated", {}, OPERATOR)])
        return True

    def _row(self, task: str) -> Row | None:
        """The row `task` names, or None when it has none or the History is not attached."""
        if self._engine is None:
            return None
        with self._engine.connect() as db:
            return rows.load_at(db, task, with_comments=False)[0]

    def _saved(self, task: str, head: int, events: list[NewEvent]) -> None:
        """Append `events` to `task`'s History over `head` and save its row, and card fields with them."""
        assert self._store is not None and self._engine is not None
        with self._engine.begin() as db:
            appended = self._store.append(KIND, task, head, events, connection=db, fold=False)
            row, seq = rows.load_at(db, task, with_comments=False) if head else (None, 0)
            self._writer.write(db, appended, row, seq)

    def elsewhere(self, task: str, session: str) -> str | None:
        """The key of another task whose session row names `session`, which so takes no second task; None for none, or
        before the log's engine is known."""
        if self._engine is None:
            return None
        from starpulse.event_log.sessions import tasks as session_tasks  # noqa: PLC0415 -- loading a native board loads no pydantic

        with self._engine.connect() as db:
            return session_tasks.elsewhere(db, task, session)

    def append(self, task: str, actor: str, events: list[Event], *, head: int | None = None, lane: str = "") -> None:
        """Append `events` to `task`'s History at the head read. A `head` the History has moved past raises
        `StaleVersion`. A write that archives the task into `lane` records that lane as a move does.

        The row, its criteria and card fields are saved in the transaction that appends, from the row read
        and the Events appended, so a read finds them at once. Inside a feed's `lane_writes.recording`, a move's lane row is written in the same transaction, so
        a move it fails to record is refused."""
        store, engine = self._store, self._engine
        if store is None or engine is None:
            return
        try:
            recorder = lane_writes.recorder()
            with writing(engine) as db:  # the head, the row and the append are read and written under one lock
                standing = rows.head(db, task)  # the store's write reads it no more
                held = standing[1] if standing else 0
                if head is not None and held != head:
                    raise StaleVersion(f"{task} moved from {head} to {held}")
                if not held:
                    raise Refused(f"{task} has no History, so it takes no write")
                row, seq = rows.load_at(db, task)
                assert row is not None
                if not events:
                    return
                moved = next((str(payload["to"]) for name, payload in events if name == "Transitioned"), None)
                if moved is None and lane and any(name == "Archived" for name, _ in events):
                    moved = lane
                new = [self._new(name, payload, actor) for name, payload in events]
                at = time.time()
                record = None if moved is None or recorder is None else recorder(task, moved, at, row["type"])
                appended = store.append(KIND, task, held, new, at=at, connection=db, fold=False, standing=standing)
                self._writer.write(db, appended, row, seq)
                if record is not None:
                    record(db)  # the move and its lane row land together, or neither does
        except (OSError, SQLAlchemyError, InvalidPayload) as error:
            raise Refused(f"{task}: its History could not be appended to: {error}") from error

    def applied_profile(self) -> tuple[int, ProfileJudge]:
        """The applied validation profile, read once: its revision, and the judge of one write against it."""
        if self._engine is None:
            return 0, lambda sent, stored: ([], "")
        from starpulse.board.model import validation_profile  # noqa: PLC0415 -- loading a native board loads no pydantic

        kept = kept_profile(self._engine)

        def refuse(sent: Mapping[str, Any], stored: Mapping[str, Any] | None) -> tuple[list[dict[str, Any]], str]:
            found = validation_profile.refusals(kept.rules, kept.revision, sent, stored)
            return found, validation_profile.said(found)

        return kept.revision, refuse

    def edit_write(self, task: str, row: Row | None, edit: Mapping[str, Any], enters: str = "") -> EditTask:
        """The writer's record of the field edit `edit` (an `EditTask`'s own fields) over `row`, or with none over the
        task as the writer finds it. `enters` is the status
        of a lane the task enters that `edit` names no change to, as an archive's."""
        from starpulse.event_log.writer.writes import EditTask  # noqa: PLC0415 -- same

        board = self._board
        assert board is not None
        # an edit of no checked field was checked at no revision, and the writer compares none
        unchecked: dict[str, Any] = {"profile_revision": 0}
        edit = {**unchecked, **edit}
        status = enters or edit["changes"].get("status")
        moved = row if row is None or status is None else {**row, "state_key": self.key_of(status)}
        # an archive's comment is judged as the task leaving its lane, the task actor's by the rules too
        judged_as = {"audit": True, "leaving": True} if edit.get("archived") else {}
        # the request the write is made for is its task's, and a task leaving the board takes none
        made_for = _write.get()
        own = made_for is not None and task.casefold() == made_for.casefold() and not edit.get("archived")
        request = None if (asked := checked_request()) is None else dict(asked)
        moving = None if request is None else request.pop("moving", None)
        card = task_asked()
        return EditTask(
            board={**board(), **judged_as},
            task=task,
            head=None if row is None else row["version"],
            by=writer(),
            depth=str(chain_depth() or ""),
            events=_request_events() if own else [],
            event=moving_event(),
            phase=moved is not None and self._writer.restates(row, moved),
            waits=dict(awaited()),
            request=request,
            moving=moving,
            park=None if (park := park_request()) is None else dict(park),
            card=card,
            queries=_queries(card is not None or request is not None or edit.get("reopening") is not None),
            **edit,
        )

    def parked(
        self, write: EditTask, record: Mapping[str, Any], held: Mapping[str, Any]
    ) -> tuple[EditTask, Mapping[str, Any]]:
        """`write` with what its park adds, planned here over the `record` and `held` state read for a process no writer
        serves, and what the task was before it."""
        engine = self._engine
        assert engine is not None
        with engine.connect() as db:
            planned = park_plan(db, write.model_dump_json(), record, held)
        if "refused" in planned:
            raise wait_refusal(planned)
        if requested := planned["before"].get("requested"):
            hand(LaneRequest(**requested))
        added = {
            "park": None,
            "ruleless": False,
            "changes": {**write.changes, **planned["changes"]},
            "comments": [planned["comment"], *write.comments],
            "events": [*write.events, *planned["events"]],
            "drop_waits": [*write.drop_waits, *planned["drop_waits"]],
            "withdraw_ask": planned["withdraw_ask"],
        }
        return write.model_copy(update=added), planned["before"]

    def moved(
        self, write: EditTask, record: Mapping[str, Any], held: Mapping[str, Any]
    ) -> tuple[EditTask, Mapping[str, Any]]:
        """`write` as its move leaves it, planned here over the `record` and `held` state read for a process no writer
        serves, and the plan."""
        planned = move_plan(write.model_dump_json(), record, held)
        if "refused" in planned:
            raise wait_refusal(planned)
        requested = planned["requested"]
        if requested:
            hand(LaneRequest(**requested))
        request = write.request
        if planned["closing"] and request is not None:
            request = {**request, "session": ""}
        left = {
            "moving": None,
            "ruleless": write.ruleless or not planned["changes"],
            "changes": planned["changes"],
            "comments": planned["comments"],
            "events": [*write.events, *([("LaneRequested", requested)] if requested else [])],
            "request": request,
        }
        return write.model_copy(update=left), planned

    def reopened(self, write: EditTask, held: Mapping[str, Any]) -> tuple[EditTask, str]:
        """`write` as its reopen leaves it, planned here over the `held` state read for a process no writer serves, and
        the status it lands in."""
        engine = self._engine
        assert engine is not None
        with engine.connect() as db:
            planned = reopen_plan(db, write.model_dump_json(), held)
        if "refused" in planned:
            raise wait_refusal(planned)
        left = {"reopening": None, "phase": planned["working"]}
        left["changes"] = {**write.changes, "status": planned["status"]}
        return write.model_copy(update=left), planned["status"]

    def edit_by_writer(self, write: EditTask) -> Written | None:
        """Have the store's writer build and judge `write`: its verdict, or None when no writer holds the store. A task
        past the row `write` was drawn over raises `StaleVersion`."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic

        engine, task = self._engine, write.task
        if engine is None or not self.routed():
            return None
        try:
            sent = client.send(engine.url.database, write)
        except client.WriteInvalid as refusal:
            if refusal.code in ("stale_version", "profile_moved"):  # either way it is read and checked again
                raise StaleVersion(str(refusal)) from refusal
            if refusal.code == "rule_refused":
                # marked as this process's verdict marks it: the task actor's, and any archive's
                lint = (write.actor == TASK_ACTOR or bool(write.archived)) and bool(refusal.rule)
                return Written(False, str(refusal), refusal.skill, lint=lint, rule=refusal.rule)
            return Written(False, f"{task}: {refusal}")
        if sent is None:
            return None
        if "refused" in sent:
            raise wait_refusal(sent)
        if sent.get("declared"):  # the board machine's held table lacks the state the writer declared for the move
            held_reads.drop(engine)
        if requested := (parked := sent.get("parked") or {}).get("requested"):
            hand(LaneRequest(**requested))
        answer_task(sent.get("card"))
        return Written(
            True,
            f"Updated task {task}",
            warnings=tuple(sent["warnings"]),
            changed=tuple(sent.get("changed", ())),
            parked=parked or None,
        )

    def etag(self, task: str) -> str | None:
        """The `etag` of the task `task`, for a process no writer serves; None before the log's engine is known."""
        if self._engine is None:
            return None
        from starpulse.event_log.readmodel import hot_sql  # noqa: PLC0415 -- loading a native board loads no pydantic

        with self._engine.connect() as db:
            editable = db.exec_driver_sql(hot_sql.EDITABLE_OF_KEY, (task,)).scalar()
        return None if editable is None else hot_sql.etag_of(editable)

    @staticmethod
    def _new(kind: str, payload: dict[str, Any], actor: str) -> NewEvent:
        stored = json.loads(
            json.dumps(payload, default=str)
        )  # a front matter date is a datetime, which JSON cannot hold
        depth = chain_depth()
        return NewEvent(kind, stored, actor, WRITER, correlation_id=str(depth) if depth else None)
