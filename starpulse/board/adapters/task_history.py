"""The native board's writes as Events: each write folds what it changes onto the Task's row (D2).

A write reads its base from the row, folds the Events that take it to the state the write would render onto it, with a
compare-and-swap on the row's version it read. A write that fails or loses the swap writes nothing; a Task with no row
refuses every write."""

import contextlib
import json
import time
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from starpulse.board.adapters.native_record import numbered
from starpulse.board.model import lane_writes
from starpulse.board.model.acceptance import evidence_of, proof_of
from starpulse.board.model.cells import keyed
from starpulse.board.model.markdown import ARCHIVED_PREFIX
from starpulse.board.model.writes import (
    OPERATOR,
    TASK_ACTOR,
    Written,
    awaited,
    chain_depth,
    lane_request,
    moving_event,
    noted,
    request_settled,
    seed_event,
    wait_refusal,
)
from starpulse.contracts import routing
from starpulse.contracts.classification import ALLOWED, settled
from starpulse.contracts.writer import writer
from starpulse.event_log import held as held_reads
from starpulse.event_log.pinned import connected, writing
from starpulse.event_log.readmodel import rows
from starpulse.event_log.readmodel.fold import IDENTITY_KEYS as IDENTITY
from starpulse.event_log.readmodel.fold import Row, fold_into, note
from starpulse.event_log.readmodel.write_through import RowWriter
from starpulse.event_log.store import EventStore, InvalidPayload, NewEvent, StaleVersion, StoredEvent
from starpulse.event_log.store.board_tables import TASK_MACHINE
from starpulse.event_log.store.state_rows import state_index

WRITER = "native-board"
KIND = "task"

#: The record's keys that are the fold's own Task fields, by the fold's name.
_OWN = {
    "title": "title",
    "type": "type",
    "status": "state",
    "priority": "priority",
    "milestone": "milestone",
    "description": "description",
    "plan": "plan",
    "notes": "notes",
    "finalSummary": "final_summary",
    "labels": "labels",
    "dependencies": "dependencies",
    "references": "references",
    "documentation": "documentation",
    "modifiedFiles": "modified_files",
    "startCriteria": "start_criteria",
    "ask": "ask",
    "stuck": "stuck",
    **{field: field for field in ALLOWED},
}
#: The creation answers a task's History holds as fields.
ANSWERS = ("adrNeeded", "duplicateSearch", "duplicateResolution")
_OWN |= IDENTITY
#: A task row's field by the name a writer writes it under.
FIELD_NAMES = {name: key for key, name in _OWN.items()}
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


def _replayed(row: Record) -> dict[str, Any]:
    """The record a replayed `row` draws, in the shape of a task file's record."""
    record: dict[str, Any] = {key: row[name] for key, name in _OWN.items()}
    record |= {key: row[name] for key, name in (*routing.ROUTED.items(), ("frozen", "frozen"))}
    for kind, key in _KINDS.items():
        record[key] = [item for item in row["criteria"] if item["kind"] == kind]
    record["assignee"] = row["assignee"]
    record["comments"] = [{"text": item["text"]} for item in row["comments"]]
    return record


def _column(record: Record, key: str) -> Any:
    value = record.get(key)
    if key in _LISTS:
        return list(value or [])
    if key in _MAPS:
        return dict(value or {})
    if key in ("ask", "stuck"):
        return dict(value) if value else None
    if key in ("type", "priority"):
        return settled(key, value)  # a type or priority outside its enum is written as the member it reads as
    return value if key in ALLOWED else value or ""


def _field_changes(before: Record, after: Record) -> dict[str, Any]:
    return {
        name: _column(after, key)
        for key, name in _OWN.items()
        if key != "status" and _column(before, key) != _column(after, key)
    }


def _routed_changes(before: Record, after: Record) -> dict[str, Any]:
    was, now = routing.held(before), routing.held(after)
    return {name: now[name] for name in routing.ROUTED.values() if now[name] != was[name]}


def _freeze_events(before: Record, after: Record) -> list[Event]:
    """A `TaskUnfrozen` of the freeze `after` lifts and a `TaskFrozen` of the one it sets."""
    was, now = dict(before.get("frozen") or {}), dict(after.get("frozen") or {})
    if was == now:
        return []
    return ([("TaskUnfrozen", was)] if was else []) + ([("TaskFrozen", now)] if now else [])


def _continued(old: list[dict[str, Any]], new: list[dict[str, Any]], given: set[int]) -> list[int | None]:
    """The number each criterion of `new` had in `old`, None for a new one: the one of its number and text, else of its
    text, else of its number when the writer sent that number (one of `given` it did not)."""
    free = {held["n"]: held["text"] for held in old}
    was: list[int | None] = [None] * len(new)
    for same in (
        lambda entry, n: n == entry["n"] and free[n] == entry["text"],
        lambda entry, n: free[n] == entry["text"],
        lambda entry, n: n == entry["n"] and n not in given,
    ):
        for at, entry in enumerate(new):
            if was[at] is None and (found := next((n for n in free if same(entry, n)), None)) is not None:
                was[at] = found
                del free[found]
    return was


def _relisted(before: Record, after: Record) -> list[dict[str, Any]]:
    """`after`'s criteria as the fold keeps them, each naming the number it had in `before`."""
    old, new = _criteria(before), _criteria(after)
    was = [n for kind, key in _KINDS.items() for n in _continued(old[kind], new[kind], numbered(key))]
    return [item | {"was": n} for item, n in zip(_fold_criteria(after), was, strict=True)]


def _criteria_events(before: Record, after: Record) -> list[Event]:
    """The criterion Events from `before` to `after`; a criterion changed any other way is one whole-list field edit."""
    events: list[Event] = []
    old, new = _criteria(before), _criteria(after)
    for kind in _KINDS:
        kept, items = old[kind], new[kind]
        # an added criterion's Event names no proof, so one with a proof relists
        grown = (
            len(items) >= len(kept)
            and not any(map(proof_of, items[len(kept) :]))
            and all(
                (a["n"], a["text"], proof_of(a)) == (b["n"], b["text"], proof_of(b))
                for a, b in zip(kept, items, strict=False)
            )
        )
        contiguous = all(item["n"] == index for index, item in enumerate(items, start=1))
        if not (grown and contiguous):
            return [("FieldsEdited", {"changes": {"criteria": _relisted(before, after)}})]
        for old_item, item in zip(kept, items, strict=False):
            if bool(old_item.get("checked")) != bool(item.get("checked")):
                checked = {"kind": kind, "n": item["n"], "checked": bool(item.get("checked"))}
                events.append(("CriterionChecked", checked | _evidence(item)))
        for item in items[len(kept) :]:
            events.append(("CriterionAdded", {"kind": kind, "text": item["text"]}))
            if item.get("checked"):
                events.append(("CriterionChecked", {"kind": kind, "n": item["n"], "checked": True}))
    return events


def revises_plan(state: str | None, held: str, plan: str, unstarted: Collection[str]) -> bool:
    """Whether writing `plan` over `held` on a task in the State `state` changes a plan that work began under (D10).

    The first plan of a started task is no revision, and neither is a plan written while the task is still unstarted."""
    return bool(held) and plan != held and state not in unstarted


def _comment_events(before: Record, after: Record) -> list[Event]:
    """A `CommentAdded` for each comment of `after` that `before` does not hold, so a note the file holds alone is recorded
    though the History holds others the file lacks."""
    held = Counter(item.get("text", "") for item in _comments(before))
    events: list[Event] = []
    for item in _comments(after):
        text = item.get("text", "")
        if held[text]:
            held[text] -= 1
        else:
            events.append(("CommentAdded", {"text": text}))
    return events


def _events(
    before: Record, after: Record | None, note: str, key_of: Callable[[object], str | None] = keyed
) -> list[Event]:
    """The Events that take `before` to `after`; None is a task that left the board."""
    if after is None:
        return ([("CommentAdded", {"text": f"{ARCHIVED_PREFIX} {note}"})] if note else []) + [("Archived", {})]
    events: list[Event] = []
    if changes := _field_changes(before, after) | _routed_changes(before, after):
        events.append(("FieldsEdited", {"changes": changes}))
    events += _freeze_events(before, after)
    if before.get("status") != after.get("status"):
        status = after.get("status")
        moved = {"from": before.get("status"), "to": status, "state_key": key_of(status) or ""}
        events.append(("Transitioned", moved | ({"event": event} if (event := moving_event()) else {})))
    events += _criteria_events(before, after)
    events += _comment_events(before, after)
    if (before.get("assignee") or "") != (after.get("assignee") or ""):
        held = after.get("assignee")
        events.append(("Claimed", {"assignee": held}) if held else ("Released", {}))
    return events


def _mark_note(events: list[Event]) -> None:
    """Mark the park note among `events`: the last comment the write adds."""
    for at in range(len(events) - 1, -1, -1):
        kind, payload = events[at]
        if kind == "CommentAdded":
            events[at] = (kind, payload | {"parkNote": True})
            return


def _request_events() -> list[Event]:
    """The `LaneRequested` of the request the write is made for, the `LaneRequestSettled` of the one it answers and the typed seed Event it carries."""
    events: list[Event] = []
    if request := lane_request():
        payload = {"kind": request.kind, "by": request.by, "reason": request.reason}
        events.append(("LaneRequested", payload | ({"lane": request.lane} if request.lane else {})))
    if (version := request_settled()) is not None:
        events.append(("LaneRequestSettled", {"request": version}))
    if (seed := seed_event()) is not None:
        events.append(seed)
    return events


def _plan_reason(args: tuple[Any, ...]) -> str:
    """The reason an edit's changes (its first argument) give for rewriting the plan; blank when it gives none."""
    changes = args[0] if args else None
    return str(changes.get("planReason") or "").strip() if isinstance(changes, Mapping) else ""


def _fields(events: Sequence[StoredEvent]) -> list[str]:
    """What the events set: each field a `FieldsEdited` names, and the type of every other event."""
    names: set[str] = set()
    for event in events:
        changes = event.payload.get("changes") if event.type == "FieldsEdited" else None
        names.update(changes if isinstance(changes, dict) and changes else (event.type,))
    return sorted(names)


class Refused(Exception):
    """A write whose Events its Task's History could not take: nothing is written."""


class RuleRefused(Refused):
    """A write the board's rules refuse, judged as it was committed; `skill` is the one the broken rule, keyed `rule`,
    names."""

    def __init__(self, message: str, skill: str, rule: str) -> None:
        super().__init__(message)
        self.skill, self.rule = skill, rule


@dataclass
class Judgement:
    """What the board's rules say of the write being committed. `inputs` are what the store's writer judges it from
    (`earlier` and `after` as `{front, body}`, `typed`, and `ruleless`). `pending` is this process's verdict while it
    is left to the writer, to be asked for when the writer does not judge the write."""

    inputs: dict[str, Any]
    pending: Callable[[], Written] | None = None
    warnings: tuple[str, ...] = ()

    def judge_here(self) -> None:
        """Ask for a pending verdict, raising `RuleRefused` when it refuses the write."""
        if (pending := self.pending) is None:
            return
        self.pending = None
        if not (verdict := pending()).ok:
            raise RuleRefused(verdict.output, verdict.skill, verdict.rule)
        self.warnings = verdict.warnings


@dataclass(frozen=True)
class _Write:
    history: TaskHistory
    unstarted: Collection[str] | None
    reason: str
    moves: bool
    task: str


_write: ContextVar[_Write | None] = ContextVar("task_write", default=None)
_judging: ContextVar[Judgement | None] = ContextVar("judging", default=None)


@contextlib.contextmanager
def judging(judgement: Judgement) -> Any:
    """Commit the write inside under the board rules, as `judgement` holds them."""
    token = _judging.set(judgement)
    try:
        yield
    finally:
        _judging.reset(token)


def edited_by_writer(task: str, row: Row, edit: Mapping[str, Any], enters: str = "") -> Written | None:
    """`TaskHistory.edit_by_writer` of the recorded write under way; None outside one."""
    if (write := _write.get()) is None:
        return None
    # the request the write is made for is its task's, and a task leaving the board takes none
    own = task.casefold() == write.task.casefold() and not edit.get("archived")
    return write.history.edit_by_writer(task, row, edit, _request_events() if own else [], enters)


def writer_judges() -> bool:
    """Whether the write being recorded goes to the store's writer, which judges it under the board rules."""
    return (write := _write.get()) is not None and write.history.routed()


def _comment_by_writer(engine: Engine, task: str, texts: Sequence[str], actor: str) -> bool | None:
    """Whether the store's writer added `texts` to `task`'s comments; None when no writer holds the store."""
    from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic
    from starpulse.event_log.writer.writes import CommentTask  # noqa: PLC0415 -- same

    if not client.routes(engine.url.database):
        return None
    write = CommentTask(task=task, texts=list(texts), actor=actor, by=writer(), depth=str(chain_depth() or ""))
    return client.send(engine.url.database, write)


def appended(
    task: str,
    after: Record | None,
    actor: str,
    *,
    created: bool = False,
    note: str = "",
    rehydrates: bool = False,
    before: Record | None = None,
    head: int | None = None,
    lane: str = "",
) -> None:
    """Append the Events that take `task`'s History to `after`, the file about to be rendered (None: the task leaves the
    board, with `note` as its reason), as `actor`; nothing outside a recorded write.

    `created` makes them the task's first Event, and `rehydrates` leads them with a `Rehydrated` when the task replays archived.
    `before` is the file the write replaces: the Events are what the write changed in it, so a hand edit the file held
    already is never imported by a later write; without it they diff the History's replay against `after`.
    `head` is the History's head `before` was rendered at; a History past it raises `StaleVersion`, so the write is judged and appended against one version.
    `lane` is the lane an archive (`after` None) puts the task in, which its Events do not name; blank when the board draws none.
    Raises `StaleVersion` when the History moved after it was read, and `Refused` when it cannot take the Events."""
    if (write := _write.get()) is None:
        return
    history = write.history

    def events(row: Record, revisions: Callable[[], int]) -> list[Event]:
        if after is None:
            return [] if row["archived_on"] is not None else _events({}, None, note)
        base = before if before is not None else _replayed(row)
        if write.moves and before is not None and task.casefold() == write.task.casefold():
            base = {
                **before,
                "status": _replayed(row)["status"],
            }  # an explicit move is judged against the History, not a file a hand edit already moved
        if rehydrates and row["archived"]:  # the task comes back to the lane it was archived from
            base = {**base, "status": row["previous"]}
        found = ([("Rehydrated", {})] if rehydrates and row["archived_on"] is not None else []) + _events(
            base, after, note, history.key_of
        )
        if noted(task):
            _mark_note(found)
        if write.reason and revises_plan(
            history.key_of(row["state"]), row["plan"], after.get("plan") or "", write.unstarted or ()
        ):
            found.append(("PlanRevised", {"ordinal": revisions() + 1, "reason": write.reason}))
        if task.casefold() == write.task.casefold():  # last, so a move in the same write is older than its request
            found += _request_events()
        return found

    history.append(
        task,
        actor,
        events,
        created=after if created else None,
        head=head,
        comments=after is not None and before is None,
        lane=lane,
    )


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

    def attach(self, engine: Engine, *, drawn: Mapping[str, dict] | None = None) -> None:
        """Append to `engine`'s History. Given the `drawn` machines, a write also saves the card
        fields of the row it writes, with its Events."""
        self._store, self._engine, self._writer = EventStore(engine), engine, RowWriter(drawn)

    def filed_again(self, title: str, created_by: str, *, since: float, besides: Collection[str] = ()) -> str | None:
        """`rows.filed_again`, read in this thread's open write; None before the History is attached."""
        if self._engine is None:
            return None
        with connected(self._engine) as db:
            return rows.filed_again(db, created_by, title, since, besides)

    def open_twin(self, title: str, description: str) -> tuple[str, str] | None:
        """The key and lane of the open task holding this `title` and `description`, or None, as before any history is
        attached."""
        if self._engine is None:
            return None
        with connected(self._engine) as db:
            return rows.open_twin(db, title, description)

    def recorded(
        self, write: Callable[..., Written], *, unstarted: Collection[str] | None = None, moves: bool = False
    ) -> Callable[..., Written]:
        """`write` (a verb taking a task id first) with each change of a file it makes appended to its Task's History first,
        through `appended`, `archived` and `rehydrated`; a write whose append fails or loses its swap is not ok.

        `unstarted` (an edit's lanes where work has not begun) makes a plan change with a `planReason` in the changes also
        append a numbered `PlanRevised`. `moves` marks `write` an explicit move to a status, whose `Transitioned` for the moved task compares the
        History's status, not the file's, so a file a hand edit already moved there still records the move; another
        task the move edits (an archive's dependents) keeps its file's status as the base."""

        def run(task: str, *args: Any, **kwargs: Any) -> Written:
            reason = _plan_reason(args) if unstarted is not None else ""
            token = _write.set(_Write(self, unstarted, reason, moves, task))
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

    def backfilled(self, task: str, record: Record) -> bool:
        """Append a `FieldsEdited` of each creation answer `record` holds and `task`'s History lacks; whether it did."""
        row = self._row(task)
        if row is None:
            return False
        if not (
            changes := {IDENTITY[key]: record[key] for key in ANSWERS if record.get(key) and not row[IDENTITY[key]]}
        ):
            return False
        self._saved(task, row["version"], [self._new("FieldsEdited", {"changes": changes}, OPERATOR)])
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

    def append(
        self,
        task: str,
        actor: str,
        events: Callable[[Record, Callable[[], int]], list[Event]],
        *,
        created: Record | None = None,
        head: int | None = None,
        comments: bool = True,
        lane: str = "",
    ) -> None:
        """Append what `events` makes of `task`'s row at the head read, at that head; a created task's `TaskCreated` of
        `created` at none. `events` takes the row and a count of the plan revisions the History holds, read when asked. A
        `head` the History has moved past raises `StaleVersion`. A write that creates the task, or archives it into `lane`, records that lane as a move does.

        The row, its criteria and card fields are saved in the transaction that appends, from the row read
        and the Events appended, so a read finds them at once. The row lists its comments only when `comments`. Inside a feed's `lane_writes.recording`, a move's lane row is written in the same transaction, so
        a move it fails to record is refused."""
        store, engine = self._store, self._engine
        if store is None or engine is None:
            return
        try:
            if created is None and self._by_writer(task, actor, events, head, comments):
                return
            if (judgement := _judging.get()) is not None:
                judgement.judge_here()  # this process writes it, so no writer judges it
            recorder = lane_writes.recorder()
            with writing(engine) as db:  # the head, the row and the append are read and written under one lock
                standing = rows.head(db, task)  # the store's write reads it no more
                held = standing[1] if standing else 0
                if head is not None and held != head:
                    raise StaleVersion(f"{task} moved from {head} to {held}")
                row, seq, kind = None, 0, ""
                if created is not None:
                    if held:
                        raise Refused(f"{task} already has a History")
                    batch: list[Event] = [("TaskCreated", seed(created, 0.0))]
                    kind = str(created.get("type") or "")
                elif not held:
                    raise Refused(f"{task} has no History, so it takes no write")
                else:
                    row, seq = rows.load_at(db, task, with_comments=comments)
                    assert row is not None
                    kind = row["type"]
                    batch = events(row, lambda: row["plan_revisions"])
                if not batch:
                    return
                moved = next((str(payload["to"]) for name, payload in batch if name == "Transitioned"), None)
                if moved is None and created is not None:
                    moved = str(created.get("status") or "") or None
                elif moved is None and lane and any(name == "Archived" for name, _ in batch):
                    moved = lane
                new = [self._new(name, payload, actor) for name, payload in batch]
                at = time.time()
                record = None if moved is None or recorder is None else recorder(task, moved, at, kind)
                appended = store.append(KIND, task, held, new, at=at, connection=db, fold=False, standing=standing)
                self._writer.write(db, appended, row, seq)
                if record is not None:
                    record(db)  # the move and its lane row land together, or neither does
        except (OSError, SQLAlchemyError, InvalidPayload) as error:
            raise Refused(f"{task}: its History could not be appended to: {error}") from error

    def edit_by_writer(
        self, task: str, row: Row, edit: Mapping[str, Any], events: list[Event], enters: str = ""
    ) -> Written | None:
        """Have the store's writer build and judge the field edit `edit` (an `EditTask`'s own fields) over `row`, beside
        `events`: its verdict, or None when no writer holds the store. A task past `row` raises `StaleVersion`.
        `enters` is the status of a lane the task enters that `edit` names no change to, as an archive's."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic
        from starpulse.event_log.writer.writes import EditTask  # noqa: PLC0415 -- same

        engine, board = self._engine, self._board
        if engine is None or board is None or not self.routed():
            return None
        status = enters or edit["changes"].get("status")
        moved = row if status is None else {**row, "state_key": self.key_of(status)}
        # an archive's comment is judged as the task leaving its lane, the task actor's by the rules too
        judged_as = {"audit": True, "leaving": True} if edit.get("archived") else {}
        write = EditTask(
            board={**board(), **judged_as},
            task=task,
            head=row["version"],
            by=writer(),
            depth=str(chain_depth() or ""),
            events=events,
            event=moving_event(),
            phase=self._writer.restates(row, moved),
            waits=dict(awaited()),
            **edit,
        )
        try:
            sent = client.send(engine.url.database, write)
        except client.WriteInvalid as refusal:
            if refusal.code == "stale_version":
                raise StaleVersion(str(refusal)) from refusal
            if refusal.code == "rule_refused":
                # marked as this process's verdict marks it: the task actor's, and any archive's
                lint = (edit["actor"] == TASK_ACTOR or bool(edit.get("archived"))) and bool(refusal.rule)
                return Written(False, str(refusal), refusal.skill, lint=lint, rule=refusal.rule)
            return Written(False, f"{task}: {refusal}")
        if sent is None:
            return None
        if "refused" in sent:
            raise wait_refusal(sent)
        if sent.get("declared"):  # the board machine's held table lacks the state the writer declared for the move
            held_reads.drop(engine)
        return Written(True, f"Updated task {task}", warnings=tuple(sent["warnings"]))

    def _by_writer(
        self,
        task: str,
        actor: str,
        events: Callable[[Record, Callable[[], int]], list[Event]],
        head: int | None,
        comments: bool,
    ) -> bool:
        """Have the store's writer save what `events` makes of `task`'s row, composed over the version read, answering
        whether it did: a process the writer does not hold makes its own. The lane a move enters is recorded by the feed
        once it is answered."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic
        from starpulse.event_log.writer.writes import SaveTask  # noqa: PLC0415 -- same

        store, engine, board = self._store, self._engine, self._board
        if store is None or engine is None or board is None or not self.routed():
            return False
        judgement = _judging.get()
        with connected(engine) as db:  # the fold reads the machine's states on it, and writes nothing
            if (standing := rows.head(db, task)) is None:
                raise Refused(f"{task} has no History, so it takes no write")
            uuid, held = standing
            if head is not None and held != head:
                raise StaleVersion(f"{task} moved from {head} to {held}")
            row, seq = rows.load_at(db, task, with_comments=comments)
            assert row is not None
            batch = events(row, lambda: row["plan_revisions"])
            if not batch:
                if judgement is not None:
                    judgement.judge_here()  # nothing is sent, so no writer judges it
                return True
            new = [self._new(name, payload, actor) for name, payload in batch]
            store.check(new)
            at = time.time()
            appended = [
                StoredEvent(
                    event_id=uuid4().hex,
                    subject_kind=KIND,
                    subject_id=uuid,
                    version=held + n,
                    type=event.type,
                    at=at,
                    actor=event.actor,
                    writer=event.writer,
                    definition_hash=event.definition_hash,
                    causation_id=event.causation_id,
                    correlation_id=event.correlation_id,
                    payload=deepcopy(dict(event.payload)),
                    position=seq + n,
                    by=writer() if event.by is None else event.by,
                )
                for n, event in enumerate(new, 1)
            ]
            child_fields = ("criteria", "dependencies", "dependency_kinds", "dependency_needs", "start_criteria")
            children = deepcopy([row[name] for name in child_fields])
            folding: dict[str, tuple[Row | None, int]] = {uuid: ({**row, "comments": []}, seq)}
            fold_into(appended, folding, lambda _: (None, 0), states=state_index(db, TASK_MACHINE))
        folded = folding[uuid][0]
        assert folded is not None
        archived = next((name == "Archived" for name, _ in batch if name in ("Archived", "Rehydrated")), None)
        judged = judgement.inputs if judgement else {"earlier": None, "after": None, "typed": {}, "ruleless": False}
        stamp = datetime.fromtimestamp(at, UTC).replace(tzinfo=None).isoformat(" ", "microseconds")
        write = SaveTask(
            board=board(),
            task=task,
            head=held,
            actor=actor,
            by=appended[-1].by,
            depth=str(chain_depth() or ""),
            earlier=judged["earlier"],
            after=judged["after"],
            typed=judged["typed"],
            ruleless=judged["ruleless"],
            row={name: value for name, value in folded.items() if name != "comments"},
            milestone=folded["milestone"] or "",
            events=[(event.type, event.payload) for event in appended],
            fields=_fields(appended),
            comments=[{**note(event), "at": stamp} for event in appended if event.type == "CommentAdded"],
            children=[folded[name] for name in child_fields] != children,
            moved=None if folded["state"] == row["state"] else {"lane": folded["state_key"], "status": folded["state"]},
            phase=self._writer.restates(row, folded),
            archived=archived,
            waits=dict(awaited()),
        )
        try:
            sent = client.send(engine.url.database, write)
        except client.WriteInvalid as refusal:
            if refusal.code == "stale_version":
                raise StaleVersion(str(refusal)) from refusal
            if refusal.code == "rule_refused" and judgement is not None and judgement.pending:
                raise RuleRefused(str(refusal), refusal.skill, refusal.rule) from refusal  # worded as that verdict
            raise Refused(f"{task}: {refusal}") from refusal
        if sent is None:  # no writer holds the store
            return False
        if "refused" in sent:
            raise wait_refusal(sent)
        if judgement is not None and judgement.pending:
            judgement.warnings = tuple(sent["warnings"])
        if sent.get("declared"):  # the board machine's held table lacks the state the writer declared for the move
            held_reads.drop(engine)
        return True

    @staticmethod
    def _new(kind: str, payload: dict[str, Any], actor: str) -> NewEvent:
        stored = json.loads(
            json.dumps(payload, default=str)
        )  # a front matter date is a datetime, which JSON cannot hold
        depth = chain_depth()
        return NewEvent(kind, stored, actor, WRITER, correlation_id=str(depth) if depth else None)
