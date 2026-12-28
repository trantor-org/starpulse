"""The task records: read, edit, archive, restore and create them."""

import logging
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic import BaseModel
from sqlalchemy.exc import OperationalError

from starpulse.actor.model.move_rules import reads_field
from starpulse.board.model import start_criteria, write_steps
from starpulse.board.model.acceptance import proof_of, proven
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.claims import freezer_session, unfreeze_refusal
from starpulse.board.model.markdown import ARCHIVED_PREFIX, CLOSE_REASON, CLOSE_REQUESTED, close_comment
from starpulse.board.model.writes import (
    AGENT,
    ANONYMOUS,
    OPERATOR,
    TASK_ACTOR,
    LaneRequest,
    Written,
    awaiting,
    chain_depth,
    checking,
    noted,
    noting,
    requesting,
)
from starpulse.contracts.api.dto.errors import (
    CloseNotAllowed,
    DatabaseLocked,
    EmptyPatch,
    FinalSummaryMissing,
    HeldByAnother,
    MoveRequestRefused,
    NoDispatchEvents,
    NoEtag,
    NoRecord,
    NoSuchMove,
    NotEditable,
    OnlyDoneReopens,
    ProofRefused,
    ProofUnaccepted,
    ReasonWithoutDone,
    Refusal,
    ReopenWithOthers,
    SkillConflict,
    StaleEdit,
    StartedNotReady,
    StrikeLost,
    UnclaimableLane,
    UnfreezeRefused,
    WorkShipped,
)
from starpulse.contracts.api.dto.requests import (
    CREATE_LISTS,
    CREATE_TEXT,
    CreateRequest,
    CreateSpec,
    TaskPatchRequest,
)
from starpulse.contracts.api.dto.results import (
    Archived,
    Created,
    Edited,
    FreezeRequested,
    Reopened,
    Restored,
)
from starpulse.contracts.api.dto.task_fields import TaskEditsV1
from starpulse.contracts.policies.guards import Move
from starpulse.contracts.requests.tool_arguments import note_text
from starpulse.contracts.requests.writer import writer
from starpulse.contracts.tasks.classification import SHAPE
from starpulse.contracts.tasks.operator_ask import unasked
from starpulse.contracts.tasks.task_events import FrozenRequest
from starpulse.contracts.values.task_values import CriteriaKind, Gate, ProofKind
from starpulse.event_log.writer import client as writer_client
from starpulse.machine_engine.model.runner import bars
from starpulse.machine_engine.model.state_roles import ATTENTION, READY, WAITING, WORKING, StateRoles
from starpulse.views.application.commands.create_filing import NEW_TASK, Filed, file_on_board
from starpulse.views.application.commands.guard import (
    EDIT_LOCK,
    REPLAY_WAIT_S,
    Who,
    held_fields,
    held_state,
    held_task,
    holder_refusal,
    is_holder,
    naming,
    not_held,
    record_written,
    taken,
    who_of,
    writer_wait_refusal,
)
from starpulse.views.application.commands.lifecycle import dependency_refusal, park_task
from starpulse.views.application.commands.moves import (
    Dispatcher,
    Entrypoint,
    Live,
    claimer_refusal,
    dispatch_task,
    done_hint,
    is_remote_control,
    open_dependencies,
)
from starpulse.views.application.commands.replays import Replays, again_since
from starpulse.views.model.machine_shape import Documents

if TYPE_CHECKING:
    from starpulse.board import NativeBoard
    from starpulse.board.adapters.native_filing import Filing

__all__ = [
    "WAITS",
    "Into",
    "Onto",
    "apply_edit",
    "batch_of",
    "changed_fields",
    "comparing",
    "judged_by_writer",
    "writer_refusal",
    "record_fields",
    "create_all",
    "create_details",
    "create_one",
]

logger = logging.getLogger(__name__)


def located(feed: BoardFeed, name: str) -> tuple[str, bool, float | None]:
    """The key of the task `name` finds, whether it is archived, and when it entered its lane, waiting for a start's
    replay to place it; raises the refusal for a task the board does not hold."""
    task, held, archived, entered = feed.locate(name)
    if not (held or archived) and not feed.wait_replayed(0) and feed.wait_replayed(REPLAY_WAIT_S):
        feed.repin()
        task, held, archived, entered = feed.locate(name)
    if not held and not archived:
        raise not_held(feed, task)
    return task, not held, entered


def task_record(
    feed: BoardFeed,
    read: Callable[[str], Mapping[str, Any] | None],
    task: str,
    read_archived: Callable[[str], Mapping[str, Any] | None],
) -> dict[str, Any]:
    """The full record of `task` from the board's reader.

    The record is keyed by the task's editable fields, which the snapshot's small entry does not carry. An archived task is read through `read_archived`, its body `archived`, so a closed task stays readable. An alias
    answers with the task that carries it, never an archived ghost bearing the alias as its id.
    """
    task, archived, entered = located(feed, task)
    reader = read_archived if archived else read
    if (record := reader(task)) is None:
        raise NoRecord(task=task).refused()
    return {
        "id": record.get("uuid") or "",
        "key": task,
        "aliases": record.get("aliases", []),
        "task": task,
        "record": {key: value for key, value in record.items() if key != "dependencyKinds"},  # on each dependency item
        "archived": archived,
        "entered": entered,
        "done": feed.roles.resting_end,
    }


#: One per route, for each keeps another type of answer: a key sent to one route never answers another's.
_FILED = Replays()  # a batch's create: the task it filed
_PATCHES = Replays()
#: The change that, named alone with no etag, adds a wait to the task, by the park reason it is.
WAITS = {"dependencies": "untilTask", "ask": "operator", "startCriteria": "until"}

#: The edit change that adds a line to the task's notes rather than setting a record field.
_APPEND_NOTES = "appendNotes"
#: The edit change that says why the plan is rewritten, recorded with the `PlanRevised` Event; it is no record field either.
_PLAN_REASON = "planReason"
#: The edit change that is the operator's answer to the stored ask; it meets the ask's criterion and is no record field.
_ANSWER = "answer"
#: The edit change that is the operator's approval of a sign-off criterion; it is no record field.
_APPROVE = "approve"


def _spelled(field: str, value: Any, roles: StateRoles) -> Any:
    """`value` as the edit compares it: a status is its State's key, however the page or the board spells it."""
    if field == "status" and isinstance(value, str):
        return roles.keyed(value)
    if field == "acceptanceCriteria":  # a read spells a word criterion's proof out, and the record leaves it unsaid
        return proven([], value)
    return value


#: The writers that ask the task actor for a move and write none: a session, named or not.
_SESSIONS = (AGENT, ANONYMOUS)


def _asked_move(roles: StateRoles, source: str, target: str) -> bool:
    """Whether a session asks the task actor for this move: a placeholder's cut, a resume or a reopen where the lane
    waits on the request, or a Waiting task's return to Ready."""
    if (source, target) == (roles.meant(WAITING), roles.meant(READY)):
        return True
    if not any(reads_field(fact, "requests:move") for fact in roles.waits.get(source, {})):
        return False
    if source == roles.resting_end:
        return target in roles.lanes
    if source in roles.hidden:
        return target in (roles.meant(READY), roles.meant(WAITING))
    return (source, target) == (roles.meant(ATTENTION), roles.meant(WORKING))


def _request_for(roles: StateRoles, source: str, target: str) -> str:
    """The request a session sends in place of its status edit from `source` to `target`; empty where it has none."""
    if target == roles.meant(WAITING) and source in roles.lanes:
        return "send `dependencies` as the only change, with no `etag`, or park it on an event with `board_park`"
    asks = any(reads_field(fact, "requests:ask") for fact in roles.waits.get(source, {}))
    if (source, target) == (roles.meant(WORKING), roles.meant(ATTENTION)) and asks:
        return "ask the operator with `board_ask`"
    if _asked_move(roles, source, target):
        return f"send `moveTo` {target} with a `comment` and no `status`"
    return ""


def _not_an_edit(task: str, request: str) -> Refusal:
    return SkillConflict(error=f"the task actor moves {task}, not an edit: {request}", skill="").refused()


def _accepts(known: Documents, proof: Mapping[str, str]) -> bool:
    return proof["event"] in known.get(proof["machine"], {}).get("events", {})


def _unaccepted(
    written: Sequence[Any], held: Sequence[Mapping[str, Any]], accepted: Callable[..., Documents]
) -> Refusal | None:
    """The refusal of the first `written` criterion that newly names an event StarPulse does not accept. One `held`
    already stays: a machine removed since leaves its task waiting."""
    named = [proof_of(dict(item)) for item in written if not isinstance(item, str)]
    kept = [proof_of(item) for item in held]
    if not (new := [proof for proof in named if proof.get("proof") == ProofKind.EVENT and proof not in kept]):
        return None
    known = accepted({proof["machine"] for proof in new})
    for proof in new:
        if not _accepts(known, proof):
            return ProofUnaccepted(machine=proof["machine"], event=proof["event"]).refused()
    return None


def _lost_strike(board: NativeBoard, task: str, changes: Mapping[str, Any]) -> Refusal | None:
    """The refusal of the first criterion `changes` strikes as moved to a criterion that another task than `task` lacks."""
    for item in changes.get("acceptanceCriteria") or []:
        to = (item.get("evidence") or {}).get("to") or {}
        if not (other := to.get("task")) or other.casefold() == task.casefold():
            continue
        numbers = [held["n"] for held in (board.read_archived(other) or {}).get("acceptanceCriteria") or []]
        if to["n"] not in numbers:
            return StrikeLost(task=other, number=to["n"], numbers=numbers).refused()
    return None


def _not_editable(task: str, etag: str | None, fields: Mapping[str, Any]) -> Refusal | None:
    """The refusal of an edit of `fields` that names no field of a record, or no etag."""
    for field in fields:
        if field not in TaskEditsV1.__annotations__:
            return NotEditable(task=task, field=field).refused()
    if etag is None and fields:
        return NoEtag(field=next(iter(fields))).refused()
    return None


def record_fields(changes: Mapping[str, Any]) -> dict[str, Any]:
    """The `changes` that set a record field. `appendNotes` is none: it adds to the notes as they are when the write
    lands, so no etag guards it."""
    apart = (_APPEND_NOTES, _PLAN_REASON, _ANSWER, _APPROVE)
    return {field: value for field, value in changes.items() if field not in apart}


def changed_fields(
    fields: Mapping[str, Any],
    changes: Mapping[str, Any],
    current: Mapping[str, Any],
) -> dict[str, Any]:
    todo = {field: value for field, value in fields.items() if value != current[field]}
    held = [
        each
        for each in current.get("startCriteria") or []
        if each.get("gate") == Gate.STOP and each["kind"] != CriteriaKind.PUSHBACK
    ]
    if "description" in todo and (stops := _stops(todo["description"])) != held:
        if stops:
            todo["startCriteria"] = [
                *stops,
                *(
                    each
                    for each in fields.get("startCriteria", [])
                    if each["kind"] == CriteriaKind.PUSHBACK or each.get("gate") != Gate.STOP
                ),
            ]
        else:  # an empty `startCriteria` replaces the event waits, never the stop criteria
            todo[start_criteria.CLEAR_STOPS] = True
    if "startCriteria" in fields and (omitted := _omitted_waits(fields["startCriteria"], current)):
        todo[start_criteria.DROP_WAITS] = omitted
    if _APPEND_NOTES in changes:
        todo[_APPEND_NOTES] = changes[_APPEND_NOTES]
    if _PLAN_REASON in changes and "plan" in todo:
        todo[_PLAN_REASON] = changes[_PLAN_REASON]
    if _ANSWER in changes:
        todo[_ANSWER] = {key: value for key, value in changes[_ANSWER].items() if key != "approves"}
    return todo


#: The changes whose edit this process checks over the task as it reads it, unless it names a lane: who holds the task
#: and the task actor's own memory.
_MOVES = frozenset({"stuck", "assignee", "actorMemory", "completed", "retired"})
#: Set while an `/api/v1` edit is made, whose `etag` the writer compares.
_COMPARING: ContextVar[bool] = ContextVar("comparing_etag", default=False)


@contextmanager
def comparing() -> Generator[None]:
    """Refuse an edit made inside one whose `etag` is no longer its task's."""
    token = _COMPARING.set(True)
    try:
        yield
    finally:
        _COMPARING.reset(token)


def judged_by_writer(request: TaskPatchRequest, task: str, feed: BoardFeed) -> bool:
    """Whether the writer can check and make `request` with nothing of `task` read ahead of it."""
    if "frozen" in request.changes or request.changes.get("archived") is True:
        return False
    if _reopens(request, feed):
        return True
    if "archived" in request.changes:
        return False
    if "status" in request.changes or request.move_to is not None or request.reason is not None:
        return True
    return "parkNote" not in request.changes and noted(task) is None and not request.changes.keys() & _MOVES


def _barred(feed: BoardFeed, lane: str, who: Who) -> bool:
    """Whether every edge `who` writes from the attention lane to `lane` refuses with its `ask_unanswered` guard."""
    machine = feed.machines["board"]
    edges = [
        move
        for move in machine["transitions"]
        if (move["source"], move["target"]) == (feed.roles.meant(ATTENTION), lane)
        and (not (writers := machine["writers"].get(move["event"])) or any(w["actor"] == who.actor for w in writers))
    ]
    # only this fact's `unless` clause is judged here: an `if` on another fact is the board rules' own
    facts = {"ask_unanswered": True}
    return bool(edges) and all(bars((move.get("guard") or {}).get("unless"), facts) for move in edges)


def _moving(
    request: TaskPatchRequest,
    feed: BoardFeed,
    task: str,
    who: Who,
    started: Callable[[str], bool],
    entrypoint: Entrypoint | None,
) -> dict[str, Any] | None:
    """What the writer judges a move by: what the board declares and who runs, nothing read of `task`. None for a
    request that names no lane."""
    status = request.changes.get("status")
    if status is None and request.move_to is None and request.reason is None:
        return None
    roles = feed.roles

    def keyed(label: object) -> str:
        return roles.key_of(label) or str(label).strip().casefold()

    to = None if status is None else keyed(status)
    request_to = None if request.move_to is None else keyed(request.move_to)
    working, ready = roles.meant(WORKING), roles.meant(READY)
    remote = to == working and is_remote_control(who.session, entrypoint)
    reason = request.reason
    closing = "" if reason is None else close_comment(reason, who.created_by)
    return {
        "to": to,
        "request_to": request_to,
        "moves": {
            source: {target: list(move["writers"]) for target, move in offered.items()}
            for source, offered in feed.lane_moves().items()
        },
        "askable": [each for each in roles.roles if request_to and _asked_move(roles, each, request_to)],
        "not_edits": [each for each in roles.roles if to and _request_for(roles, each, to)],
        "barred": [lane for lane in (to, request_to) if lane and _barred(feed, lane, who)],
        "close_roles": sorted(roles.policy.get("close_with_reason", ())),
        "lanes": {
            "ready": ready,
            "waiting": roles.meant(WAITING),
            "attention": roles.meant(ATTENTION),
            "working": working,
            "resting": roles.resting_end,
        },
        "agent": who.actor == AGENT,
        "asks": who.actor in _SESSIONS,
        "session": who.session,
        "by": who.created_by,
        "reason": reason,
        "closing": closing,
        "close_requested": closing.replace(CLOSE_REASON, CLOSE_REQUESTED, 1),
        # read only for a move its answer decides
        "started": (remote or ready in (to, request_to)) and started(task),
        "remote": remote,
        # the status of an operator's move is only asked for, and leaves out the ask drawn for its lane
        "drop_ask": "ask" not in request.changes,
        "unasked": unasked(""),
    }


def _checks(request: TaskPatchRequest, feed: BoardFeed, who: Who, accepted: Callable[..., Documents]) -> dict[str, Any]:
    """What the writer checks of an edit over its task as it stands."""
    changes, sent = request.changes, request.changes.get("acceptanceCriteria")
    answer = changes.get(_ANSWER) or {}
    approve = changes.get(_APPROVE) or answer.get("approves")
    named_events = (proof_of(item) for item in sent or [] if not isinstance(item, str))
    events = [proof for proof in named_events if proof.get("proof") == ProofKind.EVENT]
    # the named machines alone: every tick of a task with an event criterion looks this up
    known = accepted({proof["machine"] for proof in events}) if events else {}
    checks: dict[str, Any] = {
        "etag": request.etag if _COMPARING.get() else None,
        "working": feed.roles.meant(WORKING),
        "ask": answer.get("ask"),
        "approve": approve,
        "own_approval": _APPROVE in changes,
        "said": {key: answer[key] for key in ("citation", "words") if "approves" in answer},
        "criteria": sent,
        "unaccepted": [(proof["machine"], proof["event"]) for proof in events if not _accepts(known, proof)],
        "no_pr": feed.without_delivery(),
        "at": datetime.now(UTC).isoformat(),
    }
    return checks


def _not_the_holder(who: Who, changes: Mapping[str, Any]) -> str:
    """The comment a session leaves on another's task with an edit that carries none."""
    return f"Edited by session {who.session}, not the holder: {', '.join(sorted(changes)) or 'parkNote'}"


def _move_refusal(feed: BoardFeed, task: str, answer: dict[str, Any]) -> Refusal | None:
    """The refusal of the move of `task` the store's writer names in `answer`, None for a refusal of no move."""
    match answer["refused"]:
        case "move_request_refused":
            return MoveRequestRefused().refused()
        case "reason_without_done":
            return ReasonWithoutDone().refused()
        case "started_not_ready":
            return StartedNotReady(task=task).refused()
        case "ask_unanswered":
            error = f"{task} is parked on a question the operator has not answered: it stays in Needs attention until they do"
            return SkillConflict(error=error, skill="").refused()
        case "not_an_edit":
            return _not_an_edit(task, _request_for(feed.roles, answer["state"], answer["column"]))
        case "no_such_move":
            return NoSuchMove(**{key: answer[key] for key in ("task", "state", "column", "moves")}).refused()
        case "not_permitted":  # worded by the move's own verdict, read now that nothing is written
            move = Move.read(feed.moves_of(task)[answer["column"]])
            return SkillConflict(error=move.for_actor(answer["actor"]).reason, skill=move.skill).refused()
        case "held_by_another":
            return HeldByAnother(**{key: answer[key] for key in ("task", "holder", "session")}).refused()
        case "close_not_allowed":
            return CloseNotAllowed(**{key: answer[key] for key in ("task", "allowed", "role")}).refused()
    return None


def writer_refusal(feed: BoardFeed, task: str, answer: dict[str, Any]) -> Refusal:
    """The refusal of the write of `task` the store's writer names in `answer`."""
    if (refused := _move_refusal(feed, task, answer)) is not None:
        return done_hint(refused, task) if answer.get("done_hint") else refused
    match answer["refused"]:
        case "stale_etag":
            return StaleEdit(ident=task, stale=["etag"], current={}).refused()
        case "not_held":
            return not_held(feed, task)
        case "stale_ask":
            return StaleEdit(answered=task, stale=["ask"], current={"ask": answer["ask"]}).refused()
        case "reopen_asked":
            unarchive = "unarchive it with `changes: {archived: false}`, then " if answer["unarchive"] else ""
            return _not_an_edit(task, unarchive + answer["request"])
        case "reopen_with_others":
            return ReopenWithOthers().refused()
        case "work_shipped":
            return WorkShipped(task=task).refused()
        case "reopen_unwritable":
            why = "is archived; restore it first" if answer["archived"] else "is not on the board"
            return SkillConflict(error=f"{task} {why}", skill="").refused()
        case "reopen_not_done":
            error = f"{task} is {answer['status'] or 'without a status'}, not Done"
            return SkillConflict(error=error, skill="").refused()
        case "stale_approval":
            held = {"acceptanceCriteria": answer["acceptanceCriteria"]}
            return StaleEdit(opened=task, stale=["acceptanceCriteria"], current=held).refused()
        case "proof":
            return ProofRefused(**{key: answer[key] for key in ("task", "deed", "number", "proof")}).refused()
        case "strike_lost":
            return StrikeLost(**{key: answer[key] for key in ("task", "number", "numbers")}).refused()
        case "proof_unaccepted":
            return ProofUnaccepted(machine=answer["machine"], event=answer["event"]).refused()
        case "final_summary":
            return FinalSummaryMissing(task=task).refused()
    return writer_wait_refusal(answer)


def _omitted_waits(sent: Sequence[Mapping[str, Any]], current: Mapping[str, Any]) -> list[str]:
    # the list was sent over the whole field as read; one of pushbacks only declares them and removes nothing
    if sent and all(each["kind"] == start_criteria.PUSHBACK for each in sent):
        return []
    held = {each["kind"] for each in current.get("startCriteria") or []}
    return sorted(held.intersection(start_criteria.WAITS) - {each["kind"] for each in sent})


def _edited_as(
    request: LaneRequest | None,
    edit: Callable[..., Written],
    task: str,
    todo: Mapping[str, Any],
    comment: str,
    actor: str,
) -> Written:
    """`edit`, recording `request` as a typed event beside the comment when the edit makes one."""
    if request is None:
        return edit(task, todo, comment, actor=actor)
    with requesting(request):
        return edit(task, todo, comment, actor=actor)


def _edit_reply(task: str, todo: Mapping[str, Any], written: Written) -> Edited:
    taken(written)
    named = {_APPEND_NOTES: "notes", _ANSWER: "startCriteria", start_criteria.CLEAR_STOPS: "startCriteria"}
    named[start_criteria.DROP_WAITS] = "startCriteria"
    changed = (named.get(field, field) for field in todo if field != _PLAN_REASON)
    return Edited(
        task=task,
        changed=list(dict.fromkeys(changed)),
        **({"advice": written.advice} if written.advice else {}),
        **({"warnings": list(written.warnings)} if written.warnings else {}),
    )


def _edited(
    request: TaskPatchRequest,
    task: str,
    feed: BoardFeed,
    board: NativeBoard,
    *,
    started: Callable[[str], bool],
    entrypoint: Entrypoint | None = None,
    accepted: Callable[..., Documents] = lambda *_: {},
) -> Edited:
    """One edit, as `apply_edit` runs it.

    An edit of a field names the `etag` it was read at, which its caller has compared, so another writer's change is
    never overwritten. The writer refuses a whole edit or writes all of it, and its refusal carries the skill that
    satisfies it. `changes` may also hold `appendNotes`, text added to the end of the notes as they are when the write
    lands, which needs no etag and is reported as `notes`; and `planReason`, why the plan changes, which a plan rewritten
    after work began needs. A non-blank `comment` is written even when every change already holds, which reports no
    changed field: a client that can only name a field to comment on sends the one it leaves as it is.
    """
    if not request.changes and not (request.comment or "").strip() and not noted(task):
        raise EmptyPatch().refused()
    who = who_of(request)
    if judged_by_writer(request, task, feed):
        moving = _moving(request, feed, task, who, started, entrypoint)
        return _kept(request, task, who, feed, board, accepted, moving)
    changes, comment = request.changes, request.comment or ""
    if (task_row := held_fields(feed, task)) is None:
        raise not_held(feed, task)
    if holder_refusal(feed, task_row, task, who) is not None and not comment.strip():
        comment = _not_the_holder(who, changes)
    write_steps.step("check")
    # read afresh under the task's lock: what the checks read is what the edit writes over
    with feed.recording_of(task), board.one_row(task):
        write_steps.step("edit_lock")
        if (current := board.read(task)) is None:
            raise NoRecord(task=task).refused()
        fields = record_fields(changes)
        if refused := _not_editable(task, request.etag, fields):
            raise refused
        todo = changed_fields(
            fields,
            changes,
            current,
        )
        if _ANSWER in todo and who.session:  # the actor wakes no session about the answer it recorded itself
            todo[_ANSWER] = {**todo[_ANSWER], "writer": who.session}
        if "dependencies" in todo and (refused := dependency_refusal(feed, todo["dependencies"])):
            raise refused
        if refused := _lost_strike(board, task, todo):
            raise refused
        checks = _checks(request, feed, who, accepted)
        with (
            checking(checks),
            awaiting({"depends": list(todo.get("dependencies") or [])}, partial(writer_refusal, feed, task)),
        ):
            if not todo and not comment.strip() and not noted(task) and not checks["approve"]:
                return Edited(task=task, changed=[])
            write_steps.step("load")
            written = record_written(feed, task, who, lambda: board.edit(task, todo, comment, actor=who.actor))
        reply = _edit_reply(task, todo, written)
        # an approval checks a criterion with no such field sent
        if "acceptanceCriteria" in written.changed and "acceptanceCriteria" not in reply.changed:
            reply.changed.append("acceptanceCriteria")
        # a change sent is not a change stored: a scope the write leaves as it was is not named
        if "startCriteria" in reply.changed and (board.read(task) or {}).get("startCriteria") == current.get(
            "startCriteria"
        ):
            reply.changed.remove("startCriteria")
    return reply


def _kept(
    request: TaskPatchRequest,
    task: str,
    who: Who,
    feed: BoardFeed,
    board: NativeBoard,
    accepted: Callable[..., Documents],
    moving: Mapping[str, Any] | None,
) -> Edited:
    """An edit the writer checks and makes, a lane move among them: nothing of the task is read ahead of it."""
    changes, comment = request.changes, request.comment or ""
    fields = record_fields(changes)
    if refused := _not_editable(task, request.etag, fields):
        raise not_held(feed, task) if held_fields(feed, task) is None else refused
    todo = dict(fields)
    # with no writer, nothing else checks `depends`, and the edit would store a name nothing answers to
    if "dependencies" in todo and (refused := dependency_refusal(feed, todo["dependencies"])):
        raise refused
    if refused := _lost_strike(board, task, todo):
        raise refused
    if _APPEND_NOTES in changes:
        todo[_APPEND_NOTES] = changes[_APPEND_NOTES]
    if _PLAN_REASON in changes and "plan" in todo:
        todo[_PLAN_REASON] = changes[_PLAN_REASON]
    if _ANSWER in changes:
        answer = {key: value for key, value in changes[_ANSWER].items() if key != "approves"}
        todo[_ANSWER] = answer | ({"writer": who.session} if who.session else {})
    checks = _checks(request, feed, who, accepted)
    # read from the request alone: an edit that names its lane already sends what these would add
    if "description" in changes:
        checks["stops"] = _stops(changes["description"])
    if "startCriteria" in changes:
        checks["lists_waits"] = True
    if who.actor == AGENT and who.session and not comment.strip():
        checks |= {"session": who.session, "note": _not_the_holder(who, changes)}
    if moving is not None:
        checks["moving"] = moving
    write_steps.step("check")
    waits = {"depends": list(todo.get("dependencies") or [])}
    with feed.recording_of(task), checking(checks), awaiting(waits, partial(writer_refusal, feed, task)):
        write_steps.step("edit_lock")
        write_steps.step("load")
        written = record_written(feed, task, who, lambda: board.edit(task, todo, comment, actor=who.actor))
    # a task the board does not hold is told so: only a refused write reads for it
    if not written.ok and held_fields(feed, task) is None:
        raise not_held(feed, task)
    taken(written)
    if "status" in todo and not written.changed:  # a batch's write has not landed, so it names no change yet
        writer_client.once_sent(partial(_record_landing, task, who, feed))
    named = {_APPEND_NOTES: "notes", _ANSWER: "startCriteria"}
    stored = [named.get(field, field) for field in todo if named.get(field, field) in written.changed]
    # an approval checks a criterion, and a rewritten description restates the stop criteria, with no such field sent
    stored += [field for field in ("acceptanceCriteria", "startCriteria") if field in written.changed]
    return _edit_reply(task, dict.fromkeys(stored), written)


def _archive_one(
    feed: BoardFeed, archive: Callable[..., Written], edit: Callable[..., Written], task: str, reason: str, who: Who
) -> Archived:
    """Archive one `task` for `_patched`."""
    if (state := held_state(feed, task)) is None:
        if feed.is_archived(task):
            return Archived(task=task, requested=False)  # a retry of a write that applied
        raise not_held(feed, task)
    requested = who.actor == AGENT and state != feed.roles.resting_end
    if requested:
        # the comment opens as an archive's does, so the board's archive rule asks the same reason of the request
        asked = LaneRequest("archive", who.created_by, reason.strip())
        written = record_written(
            feed,
            task,
            who,
            lambda: _edited_as(asked, edit, task, {}, f"{ARCHIVED_PREFIX} {reason.strip()}".strip(), who.actor),
        )
    else:
        written = record_written(feed, task, who, lambda: archive(task, reason, actor=who.actor))
    taken(written)
    return Archived(task=task, requested=requested)


def _unconfirmed(frozen: Mapping[str, Any], live: Live | None) -> bool:
    """Whether the harness no longer confirms the freezing session running: the task actor rechecks it before it lifts."""
    return bool(session := freezer_session(frozen)) and live is not None and not live(session)


def _freeze_requested(
    task: str,
    freeze: FrozenRequest | None,
    who: Who,
    feed: BoardFeed,
    edit: Callable[..., Written],
    started: Callable[[str], bool],
    live: Live | None,
) -> FreezeRequested:
    """Record a request that the task actor freeze `task`, or lift its freeze (`freeze` None): the actor alone writes
    `frozen`."""
    if (task_row := held_task(feed, task)) is None:
        raise not_held(feed, task)
    freezing = freeze is not None
    by = OPERATOR if who.actor == OPERATOR else who.created_by
    frozen = task_row.get("frozen")
    if (
        not freezing
        and frozen
        and (why := unfreeze_refusal(task, frozen, by, started=started(task), gone=_unconfirmed(frozen, live)))
    ):
        raise UnfreezeRefused(task=task, reason=why).refused()
    reason = freeze["reason"] if freezing else ""
    request = LaneRequest("freeze" if freezing else "unfreeze", by, str(reason or ""))
    comment = f"Asked to freeze, by {by}: {reason}" if freezing else f"Asked to lift the freeze, by {by}."
    written = record_written(feed, task, who, lambda: _edited_as(request, edit, task, {}, comment, who.actor))
    taken(written)
    return FreezeRequested(task=task, request="freeze" if freezing else "unfreeze")


def _restored(task: str, who: Who, feed: BoardFeed, restore: Callable[..., Written]) -> Restored:
    taken(record_written(feed, task, who, lambda: restore(task)))
    return Restored(task=task)


def _reopened(
    request: TaskPatchRequest, task: str, who: Who, feed: BoardFeed, reopen: Callable[..., Written]
) -> Reopened:
    """The reopen `request` asks, which the writer refuses or writes: it is told what only the request and the board say."""
    changes = request.changes
    lane = str(feed.roles.key_of(changes["status"]))
    asked = {
        "etag": request.etag if _COMPARING.get() else None,
        "asks": who.actor in _SESSIONS,
        "request": _request_for(feed.roles, str(feed.roles.resting_end), lane),
        "unarchive": "archived" in changes,
        "others": bool(request.comment or changes.keys() - {"status", "archived"}),
    }
    who = who._replace(actor=TASK_ACTOR) if who.actor == AGENT else who
    reason = str(request.reason)
    with awaiting({}, partial(writer_refusal, feed, task)):
        written = record_written(feed, task, who, lambda: reopen(task, reason, actor=who.actor, asked=asked))
    taken(written)
    if not written.lane:  # a batch's write has not landed, so the lane it lands in is read once it has
        writer_client.once_sent(partial(_record_landing, task, who, feed))
    return Reopened(task=task)


def _record_landing(task: str, who: Who, feed: BoardFeed) -> None:
    held = held_fields(feed, task)
    assert held is not None  # the write that just landed holds it
    feed.record_written(task, str(held["state"]), time.time(), (who.actor, who.session, who.harness))


def _stops(description: str) -> list[dict[str, Any]]:
    """The `stop` Start Criteria a description's `## Stop Conditions` items name."""
    return start_criteria.stop_conditions(description)


def create_details(request: CreateSpec) -> dict[str, Any]:
    """The filled details of a create, as the board's writer takes them."""
    fields = {field: getattr(request, field) for field in (*CREATE_TEXT, *CREATE_LISTS)}
    details = {field: value for field, value in fields.items() if value}
    details |= {field: getattr(request, field) for field in SHAPE if getattr(request, field) is not None}
    details["description"] = request.description
    details["startCriteria"] = _stops(request.description)
    if criteria := details.get("acceptanceCriteria"):
        details["acceptanceCriteria"] = [each if isinstance(each, str) else dict(each) for each in criteria]
    if "definitionOfDone" in details:
        details["definitionOfDone"] = [{"text": item, "checked": False} for item in details["definitionOfDone"]]
    return details


class Into(NamedTuple):
    """What a create files into, and what its `claim` is held to and published through."""

    feed: BoardFeed
    board: NativeBoard
    dispatch: Dispatcher | None
    entrypoint: Entrypoint | None
    live: Live | None
    accepted: Callable[..., Documents] = lambda *_: {}
    """The machines an `event` proof may name; none by default, so no event proof is accepted."""


def _claim_barred(spec: CreateRequest, session: str, into: Into) -> Refusal | None:
    """Why `spec`'s claim is refused for a reason that needs no store."""
    if into.dispatch is None:
        return NoDispatchEvents(claim=True).refused()
    roles, status = into.feed.roles, spec.status
    if roles.meant(READY) is None or (
        status and roles.key_of(status) not in (roles.meant(READY), roles.meant(ATTENTION), roles.meant(WORKING))
    ):
        return UnclaimableLane().refused()
    return claimer_refusal(NEW_TASK, session, False, into.entrypoint, into.live)


def _locked(error: OperationalError) -> Refusal:
    """The 503 for a write the database lock outlasted, naming a migrate holding it (`lock_holders`); any other error raises."""
    if "database is locked" not in str(error):
        raise error
    return DatabaseLocked(holders=list(error.detail)).refused()


def _settled(spec: CreateRequest, task: str, into: Into, unblocked: Mapping[str, str]) -> Created:
    """`task`, filed for `spec`, its `claim` published; what could not be done is named under `unblocked` (the tasks its
    `blocks` names that the create could not make wait) and `unheld`."""
    who, feed = who_of(spec), into.feed
    left: dict[str, Any] = {"unblocked": unblocked} if unblocked else {}  # an answer omits what was done
    if spec.claim:
        try:
            dispatch_task(task, who.session, "", feed, into.dispatch, False, into.entrypoint, into.live)
        except Refusal as refused:
            left["unheld"] = refused.model.error
        write_steps.step("dispatch")
    return Created(task=task, **left)


def _first_refused(answers: Sequence[object]) -> None:
    """Raise the first refusal among a batch's `answers`, naming its item: the one a later refusal can follow from."""
    for at, answer in enumerate(answers):
        if isinstance(answer, Refusal):
            with naming(at):
                raise answer


def _on_board(
    specs: Sequence[CreateRequest],
    into: Into,
    filing: Filing,
    replays: Replays | None,
    all_or_none: bool,
) -> list[Created | Refusal]:
    """`_creates` on a board, which checks and files the specs in one write and makes the tasks their `blocks` name
    wait."""
    feed = into.feed
    keys = [] if replays is None else [spec.request_key for spec in specs if spec.request_key]
    first: dict[str, int] = {}
    with nullcontext(dict[str, Any]()) if replays is None else replays.holding(keys) as kept:
        sent: list[Filed] = []
        for at, spec in enumerate(specs):
            who = who_of(spec)  # names the writer, whom `writer` and the row then answer to
            barred = _claim_barred(spec, who.session, into) if spec.claim else None
            key = None if replays is None else spec.request_key
            repeats = None if key is None or (earlier := first.setdefault(key, at)) == at else earlier
            held = None if key is None else kept.get(key)
            sent.append(Filed(spec, who, writer(), chain_depth(), create_details(spec), barred, held, repeats))
        try:
            answers = file_on_board(sent, filing, feed, again_since(), all_or_none=all_or_none)
        except OperationalError as error:
            raise _locked(error) from error
        if all_or_none:  # before any key is kept: the board filed none of them
            _first_refused(answers)
        for key, answer in zip((one.spec.request_key for one in sent), answers, strict=True):
            if key is not None and not isinstance(answer, Refusal):
                kept[key] = answer.task
    write_steps.step("land")
    made: list[Created | Refusal] = []
    for one, answer in zip(sent, answers, strict=True):
        if isinstance(answer, Refusal):
            made.append(answer)
            continue
        earlier = None if one.repeats is None else answers[one.repeats]
        replayed = one.filed is not None or (not isinstance(earlier, Refusal | None) and earlier.task == answer.task)
        answered = Created(task=answer.task) if replayed else _settled(one.spec, answer.task, into, answer.unblocked)
        made.append(answered.model_copy(update=_waits(one.spec, answer.task, feed)))
    return made


def _waits(spec: CreateRequest, task: str, feed: BoardFeed) -> dict[str, Any]:
    """The reply fields of `task`, filed for `spec`, that say the task actor moves it to Waiting and on what; none when
    it was not filed Ready or nothing it depends on is open."""
    roles = feed.roles
    ready, waiting = roles.meant(READY), roles.meant(WAITING)
    if waiting is None or (spec.status and roles.key_of(spec.status) != ready):
        return {}
    fields = held_fields(feed, task)
    if fields is None or fields["state"] not in (ready, waiting):
        return {}
    unfinished = open_dependencies(feed, fields)
    return {"lane": waiting, "waitsOn": unfinished} if unfinished else {}


def _creates(
    specs: Sequence[CreateRequest], into: Into, replays: Replays | None, *, all_or_none: bool = False
) -> list[Created | Refusal]:
    """File `specs` on `into`'s board in one write, where a refused one leaves the others filed, or with `all_or_none`
    raises it and files none; then publish each filed one's `claim` once it commits: per spec, in order, its answer or its
    refusal. A `dependsOnNew` position names an earlier spec's task, and a session claims one task of them.

    With `replays`, a spec's `request_key` an earlier send carried answers that send's task and files nothing more. A
    board with no History yet refuses each spec."""
    for at, spec in enumerate(specs):  # a name no machine posts fails the request, as its schema does
        with naming(at) if len(specs) > 1 else nullcontext():
            if refused := _unaccepted(spec.acceptanceCriteria, [], into.accepted):
                raise refused
    if (filing := into.board.filing()) is None:
        error = "the board has no History to file it in"
        return [SkillConflict(error=f"{spec.title}: {error}", skill="", rule="").refused() for spec in specs]
    return _on_board(specs, into, filing, replays, all_or_none)


def _created(made: Created | Refusal) -> Created:
    if isinstance(made, Refusal):
        raise made
    return made


def create_all(specs: Sequence[CreateRequest], into: Into) -> list[Created]:
    """File the tasks `specs` name as one write, as `create_one` files each: all of them, or the first refusal raised,
    naming its item, which files none. A spec's `request_key` answers an earlier send's task."""
    return [_created(made) for made in _creates(specs, into, _FILED, all_or_none=True)] if specs else []


@contextmanager
def batch_of(tasks: Sequence[str], onto: Onto) -> Generator[Onto]:
    """The block that patches `tasks` as one batch, with the `onto` to patch them through. The edit lock and each task's
    recording lock are taken first, in the order a lone patch takes them before the write lock, so no writer holding one
    waits on the batch for the other. An edit whose `request_key` answered in a block that raises is forgotten, and a
    holder is told of a park once the block ends."""
    told: list[tuple[str, str]] = []
    with ExitStack() as locks:
        locks.enter_context(EDIT_LOCK)
        for task in sorted(set(tasks)):
            locks.enter_context(onto.feed.recording_of(task))
        try:
            with _PATCHES.scoped():
                yield onto._replace(tell=lambda task, why: told.append((task, why)))
        except OperationalError as error:
            raise _locked(error) from error
    if onto.tell is not None:
        for task, why in told:
            onto.tell(task, why)


def create_one(request: CreateRequest, into: Into) -> Created:
    """File the one task `request` names: its id, or the refusal raised, which files nothing.

    `blocks` names tasks that gain the new task as a dependency, a Ready one moving to Waiting; a blocked task Done,
    archived, absent or closing a cycle refuses the create, and one whose write fails is named in `unblocked` beside the
    new id.

    A `claim` files the task as held by `session`: a session that may take no task or holds another In Progress, and a
    task no dispatch would take (no Ready lane, or a `status` outside the lanes one takes), refuse the create; otherwise
    the dispatch is published once the task is filed, for the task actor to pin, and one that then fails is named in
    `unheld`.

    A task the same `session` filed under this title within the last hour answers, and its `blocks` and `claim` are done
    as asked. Otherwise a `title` and `description` an open task already holds refuse the create, naming that task.

    The card appears in its column when the board adapter next reports the task, not on this answer.
    """
    return _created(_creates([request], into, None)[0])


class Onto(NamedTuple):
    """What a patch or an archive writes to, and what it is judged against."""

    feed: BoardFeed
    board: NativeBoard
    started: Callable[[str], bool]
    dispatch: Dispatcher | None
    entrypoint: Entrypoint | None
    live: Live | None
    tell: Callable[[str, str], None] | None = None
    """Wakes a task's holder with a reason; None tells nobody."""
    accepted: Callable[..., Documents] = lambda *_: {}
    """The machines an `event` proof may name; none by default, so no event proof is accepted."""


def _reopens(request: TaskPatchRequest, feed: BoardFeed) -> bool:
    """Whether the patch reopens: a `status` back to work with its `reason`, which otherwise goes only with Done. The
    board refuses a task that is not Done."""
    status = request.changes.get("status")
    back = (feed.roles.meant(WORKING), feed.roles.meant(READY))
    return request.reason is not None and status is not None and feed.roles.key_of(status) in back


def apply_edit(request: TaskPatchRequest, task: str, onto: Onto) -> BaseModel:
    """`_patched` once per `request_key`: an edit sent again under it answers the first send's body."""
    return _PATCHES.run(request.request_key, lambda: _patched(request, task, onto))


@contextmanager
def _read_once(
    task: str, feed: BoardFeed, board: NativeBoard
) -> Generator[None]:  # the feed judges a write by the row the write reads
    with board.one_row(task) as row, feed.given_rows({} if row is None else {task: row}):
        yield


def _commented(request: TaskPatchRequest, task: str, onto: Onto) -> Edited | None:
    """Add a patch that only comments as that one comment, holding the task's recording lock alone: nothing of the task
    is read, judged or saved. None when the patch asks for more, or the board leaves the comment to the edit."""
    comment = request.comment or ""
    if request.changes or request.reason is not None or request.move_to is not None or not comment.strip():
        return None
    if noted(task):  # a park note is added by the edit, not by a comment alone
        return None
    feed, who = onto.feed, who_of(request)
    with feed.recording_of(task):
        write_steps.step("lock")
        written = onto.board.comment(task, comment, who.actor)
    if written is None:
        return None
    write_steps.step("land")
    return _edit_reply(task, {}, written)


def _patched(request: TaskPatchRequest, task: str, onto: Onto) -> BaseModel:
    """Do what the fields `request` changes say: `TaskPatchRequest` lists each."""
    feed, board, changes = onto.feed, onto.board, request.changes
    who, comment = who_of(request), request.comment or ""
    if note := changes.pop("parkNote", None):
        with noting(task, note_text(note)):
            return _patched(request, task, onto)
    if "frozen" in changes:
        with _read_once(task, feed, board):
            return _freeze_requested(task, changes["frozen"], who, feed, board.edit, onto.started, onto.live)
    if changes.get("archived") is True:
        with _read_once(task, feed, board):
            return _archive_one(feed, board.archive, board.edit, task, request.reason or "", who)
    if _reopens(request, feed):
        return _reopened(request, task, who, feed, board.reopen)
    if "archived" in changes:
        if "status" in changes:
            raise OnlyDoneReopens(
                task=task, lanes=[str(feed.roles.meant(WORKING)), str(feed.roles.meant(READY))]
            ).refused()
        return _restored(task, who, feed, board.restore)
    if (added := _commented(request, task, onto)) is not None:
        return added
    ((field, value), *others) = list(changes.items()) or [("", None)]
    parks = not others and field in WAITS and request.etag is None and request.move_to is None
    tell = partial(_tell_parked, task=task, names=changes.get("dependencies") or [], who=who, onto=onto)
    if parks:
        # the writer judges the park and plans it, so nothing of the task is read ahead of it
        return park_task(task, WAITS[field], value, comment, who, feed, board.edit, parked=tell)
    with nullcontext() if judged_by_writer(request, task, feed) else _read_once(task, feed, board):
        # read before the write: the dependencies it adds are those the task did not wait on
        held = held_fields(feed, task) if "dependencies" in changes else None
        written = _edited(
            request, task, feed, board, started=onto.started, entrypoint=onto.entrypoint, accepted=onto.accepted
        )
    if held is not None:
        tell(held)
    return written


def _tell_parked(task_row: Mapping[str, Any], task: str, names: list[str], who: Who, onto: Onto) -> None:
    """Tell the running holder of the In Progress `task_row` to stop when another writer made its task wait: the task actor
    moves it to Waiting, and no move of its reaches the session. A holder that added the wait knows of it, and a wake
    would resume one that no longer runs."""
    holder = task_row.get("assignee") or ""
    if onto.tell is None or onto.live is None or task_row["state"] != onto.feed.roles.meant(WORKING):
        return
    if not holder or is_holder(task_row, who) or not onto.live(holder):
        return
    before = {name.partition("#")[0].casefold() for name in task_row["dependencies"]}
    added = [
        name
        for name in dict.fromkeys(each.partition("#")[0] for each in names)
        if name.casefold() not in before and not onto.feed.finished([name])
    ]
    if added:
        # the instruction leads, as a wake line cuts a long value
        onto.tell(task, f"Stop work and end your turn: {task} is parked, now waiting on {', '.join(added)}")
