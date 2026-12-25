"""The task records: read, edit, archive, restore, retire and create them."""

import logging
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic import BaseModel
from sqlalchemy.exc import OperationalError

from starpulse.board.model import start_criteria, write_steps
from starpulse.board.model.acceptance import proof_of, proven, resolved, signable, unmet_by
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
    noted,
    noting,
    requesting,
    seeding,
)
from starpulse.contracts.api.dto.errors import (
    DatabaseLocked,
    EmptyPatch,
    FinalSummaryMissing,
    MoveRequestRefused,
    NoBase,
    NoBlocks,
    NoDispatchEvents,
    NoEtag,
    NoRecord,
    NotEditable,
    OnlyDoneReopens,
    OpenTwin,
    ProofRefused,
    ProofUnaccepted,
    ReasonWithoutDone,
    Refusal,
    RefusedPosition,
    ReopenWithOthers,
    SessionClaimed,
    SkillConflict,
    StaleEdit,
    UnclaimableLane,
    UnfreezeRefused,
    UnknownMilestone,
    WorkShipped,
)
from starpulse.contracts.api.dto.requests import (
    CREATE_LISTS,
    CREATE_TEXT,
    BatchPatch,
    CreateRequest,
    CreateSpec,
    TaskBatchRequest,
    TaskPatchRequest,
)
from starpulse.contracts.api.dto.results import (
    Archived,
    Completed,
    Created,
    Edited,
    FreezeRequested,
    Reopened,
    Restored,
    Retired,
    TasksBatched,
)
from starpulse.contracts.api.dto.task_fields import LandedRequest
from starpulse.contracts.api.dto.v1_tasks import TaskPatchRequestV1
from starpulse.contracts.classification import ALLOWED
from starpulse.contracts.pull_urls import pull_url
from starpulse.contracts.task_events import FrozenRequest, SeedCleared, SeedReopened
from starpulse.contracts.tool_arguments import note_text
from starpulse.contracts.writer import writer
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.views.application.commands.create_filing import NEW_TASK, Filed, file_by_writer
from starpulse.views.application.commands.guard import (
    EDIT_LOCK,
    REPLAY_WAIT_S,
    Who,
    batched,
    held_state,
    held_task,
    holder_refusal,
    is_holder,
    naming,
    not_held,
    record_written,
    taken,
    who_of,
    with_request,
    writer_wait_refusal,
)
from starpulse.views.application.commands.lifecycle import block_tasks, blocks_refusal, dependency_refusal, park_task
from starpulse.views.application.commands.moves import (
    Dispatcher,
    Entrypoint,
    Live,
    asked_refusal,
    claimer_refusal,
    close_refusal,
    dispatch_task,
    done_hint,
    holding_refusal,
    is_remote_control,
    move_refusal,
    started_refusal,
)
from starpulse.views.application.commands.replays import Replays, again_since
from starpulse.views.model.machine_shape import Documents

if TYPE_CHECKING:
    from starpulse.board import NativeBoard

__all__ = ["WAITS", "Into", "Onto", "apply_edit", "batch_of", "create_all", "create_one", "create_task", "patch_task"]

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

    The record is keyed by the task's editable fields, which the snapshot's small entry does not carry; the page
    opens it with this and sends back the value of each field it changes as the `base` of an edit. Reading is not LAN-limited, like the snapshot. An
    archived task is read through `read_archived`, its body `archived`, so a closed task stays readable. An alias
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
        "done": feed.roles.done,
    }


#: One per route, for each keeps another type of answer: a key sent to one route never answers another's.
_CREATES = Replays()
_FILED = Replays()  # a batch's create: the task it filed
_PATCHES = Replays()
#: A batch's keys apart from its ops' keys: an op run under the key its own batch holds would wait on itself.
_BATCHES = Replays()

#: The change that, named alone with no base, adds a wait to the task, by the park reason it is.
WAITS = {"dependencies": "untilTask", "ask": "operator", "startCriteria": "until"}

#: The edit change that adds a line to the task's notes rather than setting a record field.
_APPEND_NOTES = "appendNotes"
#: The edit change that says why the plan is rewritten, recorded with the `PlanRevised` Event; it is no record field either.
_PLAN_REASON = "planReason"
#: The edit change that is the operator's answer to the stored ask; it meets the ask's criterion and is no record field.
_ANSWER = "answer"
#: The edit change that is the operator's approval of a sign-off criterion; it is no record field.
_APPROVE = "approve"
#: The edit change the board's writer takes for the criteria an approval met; no request names it.
_MET = "met"
_SEED_REOPENED = "seedReopened"


def _spelled(field: str, value: Any, roles: StateRoles) -> Any:
    """`value` as the edit compares it: a status is its State's key, however the page or the board spells it."""
    if field == "status" and isinstance(value, str):
        return roles.keyed(value)
    if field == "acceptanceCriteria":  # a read spells a word criterion's proof out, and the record leaves it unsaid
        return proven([], value)
    return value


# a project thread hands a started Waiting task back as a move request: the task actor resumes its session, never this one
def _resumes(
    feed: BoardFeed,
    agent: dict[str, Any],
    task: str,
    lane: str,
    who: Who,
    entrypoint: Entrypoint | None,
    started: Callable[[str], bool],
) -> bool:
    return (
        lane == feed.roles.working
        and agent["state"] == feed.roles.waiting
        and is_remote_control(who.session, entrypoint)
        and started(task)
    )


#: The writers that ask the task actor for a move and write none: a session, named or not.
_SESSIONS = (AGENT, ANONYMOUS)


def _asked_move(roles: StateRoles, source: str, target: str) -> bool:
    """Whether a session asks the task actor for this move: a placeholder's cut, a resume or a reopen where the lane
    waits on the request, or a Waiting task's return to Ready."""
    if (source, target) == (roles.waiting, roles.ready):
        return True
    if "move_requested" not in roles.waits.get(source, {}):
        return False
    if source == roles.done:
        return target in roles.lanes
    if source in roles.hidden:
        return target in (roles.ready, roles.waiting)
    return (source, target) == (roles.attention, roles.working)


def _request_for(roles: StateRoles, source: str, target: str) -> str:
    """The request a session sends in place of its status edit from `source` to `target`; empty where it has none."""
    if target == roles.waiting and source in roles.lanes:
        return "send `dependencies` as the only change, with no `etag`, or park it on an event with `board_park`"
    if (source, target) == (roles.working, roles.attention) and "ask_requested" in roles.waits.get(source, {}):
        return "ask the operator with `board_ask`"
    if _asked_move(roles, source, target):
        return f"send `moveTo` {target} with a `comment` and no `status`"
    return ""


def _not_an_edit(task: str, request: str) -> Refusal:
    return SkillConflict(error=f"the task actor moves {task}, not an edit: {request}", skill="").refused()


def _request_refused(
    feed: BoardFeed, agent: dict[str, Any], task: str, lane: str, who: Who, started: Callable[[str], bool]
) -> Refusal | None:
    """Why a session may not ask the task actor to move `task` to `lane`, else None."""
    if not _asked_move(feed.roles, agent["state"], lane):
        return MoveRequestRefused().refused()
    return started_refusal(feed, task, lane, started) or asked_refusal(feed, agent, task, lane, who)


def _move_refused(
    feed: BoardFeed,
    agent: dict[str, Any],
    task: str,
    lane: str,
    who: Who,
    *,
    started: Callable[[str], bool],
    reasoned: bool,
    resume: bool,
) -> Refusal | None:
    if reasoned:  # a reasoned close: skips the writers, never the holder's, recorded like a freeze
        if lane != feed.roles.done:
            return ReasonWithoutDone().refused()
        # a close sent again to a task already Done holds, like any move to its own lane
        return close_refusal(feed, agent, task, who) if agent["state"] != lane else None
    if lane == agent["state"] or resume:
        return None
    request = _request_for(feed.roles, agent["state"], lane) if who.actor in _SESSIONS else ""
    # a status written beside other fields is a move: the machine offers it to `who` or it is refused
    refused = (
        started_refusal(feed, task, lane, started)
        or asked_refusal(feed, agent, task, lane, who)
        or (_not_an_edit(task, request) if request else None)
        or move_refusal(agent, task, lane, who)
        or holder_refusal(feed, agent, task, who)
    )
    if refused is None:
        return None
    closes = lane == feed.roles.done and close_refusal(feed, agent, task, who) is None
    return done_hint(refused, task) if closes else refused


def _field_refusal(
    task: str, fields: Mapping[str, Any], current: Mapping[str, Any], base: Mapping[str, Any], roles: StateRoles
) -> Refusal | None:
    for field in fields:
        if field not in current:
            return NotEditable(task=task, field=field).refused()
        if field not in base:
            return NoBase(field=field).refused()
    if stale := [
        field for field in fields if _spelled(field, current[field], roles) != _spelled(field, base[field], roles)
    ]:
        return StaleEdit(opened=task, stale=stale, current={field: current[field] for field in stale}).refused()
    return None


def _etag_refusal(task: str, etag: str | None, fields: Mapping[str, Any], current: Mapping[str, Any]) -> Refusal | None:
    """The refusal of a `/api/v1` edit of `fields`; `edit_task_v1` has already compared the etag it names."""
    for field in fields:
        if field not in current:
            return NotEditable(task=task, field=field).refused()
    if etag is None and fields:
        return NoEtag(field=next(iter(fields))).refused()
    return None


def _answer_refusal(task: str, answer: Mapping[str, Any] | None, current: Mapping[str, Any]) -> Refusal | None:
    """The refusal of an answer that names an ask the task no longer stores: it must not meet the ask that replaced it."""
    stored = [
        *start_criteria.asks(current.get("startCriteria") or []),
        *([current["ask"]] if current.get("ask") else []),
    ]
    if (named := (answer or {}).get("ask")) and named not in stored:
        return StaleEdit(answered=task, stale=["ask"], current={"ask": stored}).refused()
    return None


def _proof_refusal(task: str, actor: str, todo: Mapping[str, Any], current: Mapping[str, Any]) -> Refusal | None:
    """The refusal of a write that meets an acceptance criterion its writer may not; the task actor writes what an event
    or the operator met."""
    if "acceptanceCriteria" not in todo or actor == TASK_ACTOR:
        return None
    held = current["acceptanceCriteria"]
    if unmet := unmet_by(held, todo["acceptanceCriteria"], operator=actor == OPERATOR):
        deed, number, proof = unmet
        return ProofRefused(task=task, deed=deed, number=number, proof=proof).refused()
    return None


def _approval(
    task: str, who: Who, changes: Mapping[str, Any], current: Mapping[str, Any]
) -> dict[int, dict[str, str]] | Refusal:
    """What meets the sign-off criterion an edit approves, by number: none for an edit that approves none, or a criterion
    already met. A task change is the operator's alone; a recorded answer carries their words, whoever records it."""
    answer = changes.get(_ANSWER) or {}
    if (read := changes.get(_APPROVE)) is not None and who.actor != OPERATOR:
        return ProofRefused(task=task, deed="approval", number=read["n"], proof="sign-off").refused()
    if (read := read or answer.get("approves")) is None:
        return {}
    held = current.get("acceptanceCriteria") or []
    if (item := signable(held, read)) is None:
        return StaleEdit(opened=task, stale=["acceptanceCriteria"], current={"acceptanceCriteria": held}).refused()
    if item["checked"]:
        return {}
    said = {key: answer[key] for key in ("citation", "words") if "approves" in answer}
    return {item["n"]: {"by": OPERATOR, "at": datetime.now(UTC).isoformat()} | said}


def _unaccepted(
    written: Sequence[Any], held: Sequence[Mapping[str, Any]], accepted: Callable[[], Documents]
) -> Refusal | None:
    """The refusal of the first `written` criterion that newly names an event StarPulse does not accept. One `held`
    already stays: a machine removed since leaves its task waiting."""
    named = [proof_of(dict(item)) for item in written if not isinstance(item, str)]
    kept = [proof_of(item) for item in held]
    if not (new := [proof for proof in named if proof.get("proof") == "event" and proof not in kept]):
        return None
    known = accepted()
    for proof in new:
        if proof["event"] not in known.get(proof["machine"], {}).get("events", {}):
            return ProofUnaccepted(machine=proof["machine"], event=proof["event"]).refused()
    return None


def _summary_refusal(
    feed: BoardFeed, agent: Mapping[str, Any], task: str, todo: Mapping[str, Any], current: Mapping[str, Any]
) -> Refusal | None:
    """The refusal of the check that resolves the last open criterion of a task that ships no pull request, which the
    task actor then closes Done, while it holds no final summary."""
    if "acceptanceCriteria" not in todo or not feed.ships_no_pr(agent) or (current.get("finalSummary") or "").strip():
        return None
    now, before = todo["acceptanceCriteria"], current["acceptanceCriteria"]
    if all(map(resolved, now)) and not all(map(resolved, before)):
        return FinalSummaryMissing(task=task).refused()
    return None


def _changed(
    fields: Mapping[str, Any],
    changes: Mapping[str, Any],
    current: Mapping[str, Any],
) -> dict[str, Any]:
    todo = {field: value for field, value in fields.items() if value != current[field]}
    held = [
        each for each in current.get("startCriteria") or [] if each.get("gate") == "stop" and each["kind"] != "pushback"
    ]
    if "description" in todo and (stops := _stops(todo["description"])) != held:
        if stops:
            todo["startCriteria"] = [
                *stops,
                *(each for each in todo.get("startCriteria", []) if each["kind"] == "pushback"),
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


def _omitted_waits(sent: Sequence[Mapping[str, Any]], current: Mapping[str, Any]) -> list[str]:
    # the list was sent over the whole field as read; one of pushbacks only declares them and removes nothing
    if sent and all(each["kind"] == start_criteria.PUSHBACK for each in sent):
        return []
    held = {each["kind"] for each in current.get("startCriteria") or []}
    return sorted(held.intersection(start_criteria.WAITS) - {each["kind"] for each in sent})


def _request_move(
    todo: dict[str, Any], comment: str, lane: str, who: Who, *, moved: bool, resume: bool
) -> tuple[str, LaneRequest | None]:
    if not (moved and (who.actor == OPERATOR or resume)):
        return comment, None
    todo.pop("status", None)  # the task actor makes the operator's move from the request
    by = OPERATOR if who.actor == OPERATOR else who.created_by
    return f"Asked to move to {lane}.", LaneRequest("move", by, comment.strip(), lane)


def _request_close(todo: dict[str, Any], comment: str, reason: str, who: Who) -> tuple[str, LaneRequest | None]:
    if todo.pop("status", None) is None:  # a record already Done, which a lagging feed still shows open
        return comment, None
    return comment.replace(CLOSE_REASON, CLOSE_REQUESTED, 1), LaneRequest("close", who.created_by, reason)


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
    named[_MET] = "acceptanceCriteria"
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
    accepted: Callable[[], Documents] = dict,
) -> Edited:
    """One edit, as `patch_task` runs it.

    `base` holds the value each changed field had when the page read the task. The edit is refused 409 when any
    changed field's current value differs, naming those fields with their current values, so another writer's
    change is never overwritten; fields the edit does not touch may differ. The writer refuses a whole edit or
    writes all of it, and its refusal carries the skill that satisfies it. `changes` may also hold `appendNotes`, text
    added to the end of the notes as they are when the write lands: it needs no base and is reported as `notes`; and
    `planReason`, why the plan changes, which a plan rewritten after work began needs and which has no base either. A
    non-blank `comment` is written even when every change already holds, which reports no changed field: a client
    that can only name a field to comment on sends the one it leaves as it is.
    """
    base, changes, comment = dict(request.base), request.changes, request.comment or ""
    if not changes and not comment.strip() and not noted(task):
        raise EmptyPatch().refused()
    who = who_of(request)
    # lean: judging the task's moves costs more than the rest of a write, and only a change of lane reads them
    if (agent := held_task(feed, task, lean=True)) is None:
        raise not_held(feed, task)
    lane = (
        (feed.roles.key_of(changes["status"]) or str(changes["status"]).strip().casefold())
        if "status" in changes
        else agent["state"]
    )
    if lane != agent["state"]:
        agent["moves"] = feed.moves_of(task)
    resume = _resumes(feed, agent, task, lane, who, entrypoint, started)
    request_to = (
        None if request.move_to is None else (feed.roles.key_of(request.move_to) or request.move_to.strip().casefold())
    )
    reasoned = request.reason is not None
    # the relay of the operator's answer, Waiting to Ready, is judged by the task actor alone
    relayed = (agent["state"], request_to) == (feed.roles.waiting, feed.roles.ready)
    session_asks = request_to is not None and who.actor != OPERATOR and not relayed
    if session_asks and (refused := _request_refused(feed, agent, task, request_to, who, started)):
        raise refused
    if session_asks and agent["state"] == feed.roles.done and "Reopened from Done: " not in comment:
        comment = f"Reopened from Done: {comment.strip()}"  # the board's reopen rule reads the move's comment
    if refused := _move_refused(feed, agent, task, lane, who, started=started, reasoned=reasoned, resume=resume):
        raise refused
    closing_now = reasoned and agent["state"] != lane
    if closing_now:
        closing = close_comment(request.reason or "", who.created_by)
        comment = "\n".join(filter(None, (closing, comment.strip())))
    if holder_refusal(feed, agent, task, who) is not None and not comment.strip():
        comment = f"Edited by session {who.session}, not the holder: {', '.join(sorted(changes)) or 'parkNote'}"
    write_steps.step("check")
    with EDIT_LOCK, board.one_row(task):  # read afresh: what the stale check compares is what the edit writes over
        write_steps.step("edit_lock")
        if (current := board.read(task)) is None:
            raise NoRecord(task=task).refused()
        if refused := _answer_refusal(task, changes.get(_ANSWER), current):
            raise refused
        # `appendNotes` is no record field: it adds to the notes as they are now, so it has no base to go stale
        fields = {
            field: value
            for field, value in changes.items()
            if field not in (_APPEND_NOTES, _PLAN_REASON, _ANSWER, _APPROVE, _SEED_REOPENED)
        }
        if isinstance(request, TaskPatchRequestV1):
            refused = _etag_refusal(task, request.etag, fields, current)
        else:
            refused = _field_refusal(task, fields, current, base, feed.roles)
        if refused:
            raise refused
        todo = _changed(
            fields,
            changes,
            current,
        )
        if _ANSWER in todo and who.session:  # the actor wakes no session about the answer it recorded itself
            todo[_ANSWER] = {**todo[_ANSWER], "writer": who.session}
        if "dependencies" in todo and (refused := dependency_refusal(feed, todo["dependencies"])):
            raise refused
        if refused := _unaccepted(
            todo.get("acceptanceCriteria", []), current.get("acceptanceCriteria") or [], accepted
        ) or _proof_refusal(task, who.actor, todo, current):
            raise refused
        if refused := _summary_refusal(feed, agent, task, todo, current):
            raise refused
        if isinstance(met := _approval(task, who, changes, current), Refusal):
            raise met
        if met:
            todo[_MET] = met
        if closing_now and who.actor in (AGENT, ANONYMOUS):
            # judged as its writer's: the task actor, who makes the close, meets no rule
            taken(board.judge(task, todo, comment, actor=who.actor))
            comment, asked = _request_close(todo, comment, request.reason or "", who)
        else:
            comment, asked = _request_move(todo, comment, lane, who, moved=lane != agent["state"], resume=resume)
        if asked is None and request_to is not None:
            asked = LaneRequest("move", who.created_by, comment.strip(), request_to)
            # the task actor writes the move, so a session hears now what the board's rules say of it
            if session_asks:
                taken(board.judge(task, {**todo, "status": request_to}, comment, actor=TASK_ACTOR))
        warned: tuple[str, ...] = ()
        if isinstance(request, TaskPatchRequestV1) and asked and asked.kind == "move" and who.actor == OPERATOR:
            # the task actor writes the move, so the operator hears now which lane rules it breaks
            warned = board.judge(task, {**todo, "status": asked.lane}, comment, actor=OPERATOR).warnings
        if not todo and not comment.strip() and not noted(task):
            return Edited(task=task, changed=[])
        write_steps.step("load")
        seed = changes.get(_SEED_REOPENED)
        with awaiting({"depends": list(todo.get("dependencies") or [])}, writer_wait_refusal):
            written = record_written(
                feed, task, who, lambda: _edited_seeded(seed, asked, board.edit, task, todo, comment, who.actor)
            )
        reply = _edit_reply(task, todo, written)
        if warned:
            reply.warnings = [*warned, *(reply.warnings or [])]
        # a change sent is not a change stored: a scope the write leaves as it was is not named
        if "startCriteria" in reply.changed and (board.read(task) or {}).get("startCriteria") == current.get(
            "startCriteria"
        ):
            reply.changed.remove("startCriteria")
    return reply


def _edited_seeded(
    seed: SeedReopened | None,
    request: LaneRequest | None,
    edit: Callable[..., Written],
    task: str,
    todo: Mapping[str, Any],
    comment: str,
    actor: str,
) -> Written:
    """`_edited_as`, recording the red `seed` that reopens the task as a typed event beside the move when there is one."""
    if seed is None:
        return _edited_as(request, edit, task, todo, comment, actor)
    with seeding("SeedReopened", seed):
        return _edited_as(request, edit, task, todo, comment, actor)


def _seed_cleared(task: str, cleared: SeedCleared, who: Who, feed: BoardFeed, edit: Callable[..., Written]) -> Edited:
    """Record that the green seed run `cleared` names clears the reopen of the red seed it names: a typed event the task
    actor reads, with the comment that says so to a person."""
    if held_task(feed, task) is None:
        raise not_held(feed, task)
    comment = (
        f"A green run of the post-merge check at {cleared['commit'][:10]} (pipeline {cleared['pipeline']}) "
        f"cleared the red run at {cleared['red'][:10]} that reopened this task."
    )
    with seeding("SeedCleared", cleared):
        taken(record_written(feed, task, who, lambda: edit(task, {}, comment, actor=who.actor)))
    return Edited(task=task, changed=[])


def _archive_one(
    feed: BoardFeed, archive: Callable[..., Written], edit: Callable[..., Written], task: str, reason: str, who: Who
) -> Archived:
    """Archive one `task` for `patch_task`."""
    if (state := held_state(feed, task)) is None:
        if feed.is_archived(task):
            return Archived(task=task, requested=False)  # a retry of a write that applied
        raise not_held(feed, task)
    requested = who.actor == AGENT and state != feed.roles.done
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


def _completed(task: str, feed: BoardFeed, complete: Callable[..., Written]) -> Completed:
    if held_task(feed, task) is None:
        raise not_held(feed, task)
    taken(complete(task))
    return Completed(task=task)


def _unconfirmed(frozen: Mapping[str, Any], live: Live | None) -> bool:
    """Whether the harness no longer confirms the freezing session running: the task actor rechecks it before it lifts."""
    return bool(session := freezer_session(frozen)) and live is not None and not live(session)


def _landed_requested(
    task: str, landed: LandedRequest, who: Who, feed: BoardFeed, edit: Callable[..., Written]
) -> Edited:
    """Record a request that the task actor close `task` as landed by the pull request `landed` names: the holder's call,
    since a holder moves itself to Done never. The actor alone judges the pull request and closes, or answers with a comment."""
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    if (refused := holder_refusal(feed, agent, task, who)) is not None:
        raise refused
    url = pull_url(feed.changes, landed["repo"], landed["number"])
    request = LaneRequest("landed", who.created_by, url)
    comment = f"Asked to close as landed by {url}, by {who.created_by}."
    taken(record_written(feed, task, who, lambda: _edited_as(request, edit, task, {}, comment, who.actor)))
    return Edited(task=task, changed=[])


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
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    freezing = freeze is not None
    by = OPERATOR if who.actor == OPERATOR else who.created_by
    frozen = agent.get("frozen")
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
    task: str,
    reason: str,
    who: Who,
    feed: BoardFeed,
    reopen: Callable[..., Written],
    landed: Callable[[str], bool],
    opened: Callable[[str], bool],
) -> Reopened:
    if landed(task):
        raise WorkShipped(task=task).refused()
    who = who._replace(actor=TASK_ACTOR) if who.actor == AGENT else who
    taken(record_written(feed, task, who, lambda: reopen(task, reason, actor=who.actor, ready=opened(task))))
    return Reopened(task=task)


def _retired(task: str, retire: Callable[..., Written]) -> Retired:
    taken(retire(task))
    return Retired(task=task)


def _stops(description: str) -> list[dict[str, Any]]:
    """The `stop` Start Criteria a description's `## Stop Conditions` items name."""
    return start_criteria.stop_conditions(description)


def _create_details(request: CreateSpec) -> dict[str, Any]:
    """The filled details of a create, as the board's writer takes them."""
    fields = {field: getattr(request, field) for field in (*CREATE_TEXT, *CREATE_LISTS)}
    details = {field: value for field, value in fields.items() if value}
    details |= {field: getattr(request, field) for field in ALLOWED if getattr(request, field) is not None}
    details["description"] = request.description
    details["startCriteria"] = _stops(request.description)
    if criteria := details.get("acceptanceCriteria"):
        details["acceptanceCriteria"] = [each if isinstance(each, str) else dict(each) for each in criteria]
    if "definitionOfDone" in details:
        details["definitionOfDone"] = [{"text": item, "checked": False} for item in details["definitionOfDone"]]
    return details


class Into(NamedTuple):
    """What a create files into, and what its `claim` is held to and published through."""

    create: Callable[..., Written]
    feed: BoardFeed | None
    board: NativeBoard | None
    dispatch: Dispatcher | None
    entrypoint: Entrypoint | None
    live: Live | None
    accepted: Callable[[], Documents] = dict
    """The machines an `event` proof may name; none by default, so no event proof is accepted."""


def _claim_check(spec: CreateRequest, into: Into) -> Callable[[], Refusal | None]:
    """Judge `spec`'s claim as far as needs no store, its session's entrypoint and liveness included, and return the rest
    of the check for the write: why the session may not file a task as held by it, asked before the create so a refused
    one leaves no task."""
    session = who_of(spec).session
    barred = _claim_barred(spec, session, into)
    if barred is not None or into.feed is None:
        return lambda: barred
    feed = into.feed
    return lambda: holding_refusal(feed, NEW_TASK, session)


def _claim_barred(spec: CreateRequest, session: str, into: Into) -> Refusal | None:
    """Why `spec`'s claim is refused for a reason that needs no store."""
    if into.feed is None or into.dispatch is None:
        return NoDispatchEvents(claim=True).refused()
    roles, status = into.feed.roles, spec.status
    if roles.ready is None or (status and roles.key_of(status) not in (roles.ready, roles.attention, roles.working)):
        return UnclaimableLane().refused()
    return claimer_refusal(NEW_TASK, session, False, into.entrypoint, into.live)


def _locked(error: OperationalError) -> Refusal:
    """The 503 for a write the database lock outlasted, naming a migrate holding it (`lock_holders`); any other error raises."""
    if "database is locked" not in str(error):
        raise error
    return DatabaseLocked(holders=list(error.detail)).refused()


def _one_write(board: NativeBoard | None) -> AbstractContextManager[Any]:
    return nullcontext() if board is None else board.one_write()


def _sent_before(
    board: NativeBoard, title: str, created_by: str, new: list[str], besides: Collection[str]
) -> str | None:
    since, passed = again_since(), list(besides)
    while held := board.filed_task(title, created_by, since=since, besides=passed):
        if not new or set(new) <= set((board.read_archived(held) or {}).get("dependencies") or ()):
            return held
        passed.append(held)  # only the oldest match is answered, so the next one is asked for without it
    return None


def _filed(
    spec: CreateRequest,
    into: Into,
    new: list[str],
    reach: list[str],
    cohort: bool,
    besides: Collection[str],
    claim: Callable[[], Refusal | None] | None,
) -> str:
    """File the task `spec` names, in the lane its `status` names or else the board's starting lane, also waiting on the
    tasks `new` names, filed earlier in the same write, and return its id. `reach` is every task those new ones wait
    on, through which a `blocks` must close no cycle. `claim` is what `_claim_check` left to ask of a claimed one.

    A task the same session filed under this title within the last hour and that waits on every task `new` names is
    returned instead, one `besides` names (filed by this write already) left out: a create sent again after a restart,
    which forgot its `request_key`. Any other create whose title and description an open task holds is refused."""
    who = who_of(spec)
    feed, board = into.feed, into.board
    if board is not None and who.session and (held := _sent_before(board, spec.title, who.created_by, new, besides)):
        return held
    if board is not None and (twin := board.open_twin(spec.title, spec.description)):
        raise OpenTwin(task=twin[0], lane=twin[1]).refused()
    if claim is not None and (refused := claim()):
        raise refused
    details = _create_details(spec)
    named = str(details.get("milestone") or "").strip()
    if board is not None and named:
        held = board.read_milestone(named)
        if held is None or held["archived"] or held["id"] != named:  # open, and named by its id
            raise UnknownMilestone(milestone=named).refused()
    write_steps.step("check")
    existing = details.get("dependencies", [])
    if existing and feed is not None and (refused := dependency_refusal(feed, existing)):
        raise refused
    if new:
        details["dependencies"] = [*existing, *new]
    if spec.blocks:
        if feed is None or board is None:
            raise NoBlocks().refused()
        if refused := blocks_refusal(feed, spec.blocks, [*existing, *reach]):
            raise refused
    write_steps.step("dependencies")
    # the id is the writer's to choose, so the lane is recorded under the id the write returns
    extra = {"cohort": True} if cohort else {}
    try:
        with _one_write(board):  # a refused write takes back the number it drew
            written = record_written(
                feed,
                None,
                who,
                lambda: into.create(
                    spec.title, {**details, "created_by": writer() or who.writer}, actor=who.actor, **extra
                ),
            )
            if not written.ok:
                raise SkillConflict(error=written.output, skill=written.skill, rule=written.rule).refused()
    except OperationalError as error:
        raise _locked(error) from error
    return written.output


def _settled(spec: CreateRequest, task: str, into: Into, waits: Mapping[str, str] | None = None) -> Created:
    """`task`, filed for `spec`, added to the dependencies of each task its `blocks` names, and its `claim` published;
    what could not be done is named under `unblocked` and `unheld`. With `waits`, the store's writer made the blocked
    tasks wait in the create's own write, and `waits` names the ones it could not."""
    who, feed, board = who_of(spec), into.feed, into.board
    left: dict[str, Any] = {}  # what could not be done: a field the answer omits when nothing was
    if spec.blocks and feed is not None and board is not None:
        if (
            unblocked := waits
            if waits is not None
            else block_tasks(feed, task, spec.blocks, who, board.read, board.edit)
        ):
            left["unblocked"] = unblocked
        write_steps.step("blocks")
    if spec.claim and feed is not None:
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


def _by_writer(
    specs: Sequence[CreateRequest], into: Into, replays: Replays | None, all_or_none: bool
) -> list[Created | Refusal] | None:
    """`_creates` with the store's writer filing them; None when this process files them itself."""
    board, feed = into.board, into.feed
    if board is None or feed is None or board.filing() is None:
        return None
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
            sent.append(Filed(spec, who, writer(), chain_depth(), _create_details(spec), barred, held, repeats))
        try:
            answers = file_by_writer(sent, board, feed, again_since(), all_or_none=all_or_none)
        except OperationalError as error:
            raise _locked(error) from error
        if answers is None:
            return None
        if all_or_none:  # before any key is kept: the writer filed none of them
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
        made.append(Created(task=answer.task) if replayed else _settled(one.spec, answer.task, into, answer.unblocked))
    return made


def _creates(
    specs: Sequence[CreateRequest], into: Into, replays: Replays | None, *, all_or_none: bool = False
) -> list[Created | Refusal]:
    """File `specs` in one write transaction under one write lock, each in a savepoint of it, so a refused one leaves the
    others filed, or with `all_or_none` raises it and files none; then do each filed one's `blocks` and `claim` once it
    commits: per spec, in order, its answer or its refusal. A `dependsOnNew` position names an earlier spec's task, and a
    session claims one task of them.

    With `replays`, a spec's `request_key` an earlier send carried answers that send's task and files nothing more.
    A process that routes to the store's writer has it file them (`_by_writer`)."""
    for at, spec in enumerate(specs):  # a name no machine posts fails the request, as its schema does
        with naming(at) if len(specs) > 1 else nullcontext():
            if refused := _unaccepted(spec.acceptanceCriteria, [], into.accepted):
                raise refused
    if (answers := _by_writer(specs, into, replays, all_or_none)) is not None:
        return answers
    # before the write lock: a session question leaves the store, and every other write waits behind the lock's holder
    claims = [_claim_check(spec, into) if spec.claim else None for spec in specs]
    cohort = len(specs) > 1
    filed: list[str | Refusal] = []
    reach: list[list[str]] = []  # per spec, every task its new task waits on, through the earlier new ones too
    replayed: set[int] = set()
    claimed: set[str] = set()
    try:
        with nullcontext() if replays is None else replays.scoped(), _one_write(into.board):
            for at, spec in enumerate(specs):
                positions: list[int] = getattr(spec, "dependsOnNew", [])
                new = [made for p in positions if isinstance(made := filed[p], str)]
                through = list(dict.fromkeys(task for p in positions for task in reach[p]))
                reach.append(list(dict.fromkeys([*new, *through, *(spec.dependencies or [])])))
                ran: list[bool] = []
                try:
                    if spec.claim and spec.session in claimed:
                        raise SessionClaimed(session=str(spec.session)).refused()
                    if gone := [(place, p) for place, p in enumerate(positions) if not isinstance(filed[p], str)]:
                        raise RefusedPosition(at=gone[0][0], position=gone[0][1]).refused()

                    def file_one(
                        spec: CreateRequest = spec,
                        new: list[str] = new,
                        through: list[str] = through,
                        ran: list[bool] = ran,
                        claim: Callable[[], Refusal | None] | None = claims[at],
                    ) -> str:
                        ran.append(True)
                        besides = [t for t in filed if isinstance(t, str)]
                        return _filed(spec, into, new, through, cohort, besides, claim)

                    filed.append(file_one() if replays is None else replays.run(spec.request_key, file_one))
                except Refusal as refused:
                    filed.append(refused)
                    continue
                if not ran:
                    replayed.add(at)
                if spec.claim:
                    claimed.add(str(spec.session))
            if all_or_none:  # inside the write, which the raise rolls back
                _first_refused(filed)
    except OperationalError as error:
        raise _locked(error) from error
    return [
        made if isinstance(made, Refusal) else Created(task=made) if at in replayed else _settled(spec, made, into)
        for at, (spec, made) in enumerate(zip(specs, filed, strict=True))
    ]


def _created(made: Created | Refusal) -> Created:
    if isinstance(made, Refusal):
        raise made
    return made


def create_all(specs: Sequence[CreateRequest], into: Into) -> list[Created]:
    """File the tasks `specs` name as one write, as `create_task` files each: all of them, or the first refusal raised,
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


def _edit_each(edits: Sequence[BatchPatch], onto: Onto) -> list[Any]:
    """Run `edits` in one write transaction under one write lock, each in a savepoint of it, so a refused one leaves the
    others written and a later one reads what an earlier one wrote: in order, the body of each or its refusal."""
    if not edits:
        return []
    tasks = [onto.feed.locate(edit.task)[0] for edit in edits]
    with batch_of(tasks, onto) as held, _one_write(onto.board):

        def one(at: int) -> BaseModel:
            with _one_write(onto.board):  # a refused edit undoes its writes alone
                return apply_edit(edits[at], tasks[at], held)

        return batched(range(len(edits)), one)


def _batched(request: TaskBatchRequest, into: Into, onto: Onto) -> TasksBatched:
    made = _creates(request.creates, into, _FILED) if request.creates else []  # no creates take no write lock
    creates = [one.model if isinstance(one, Refusal) else one for one in made]
    return TasksBatched(creates=creates, patches=_edit_each(request.patches, onto))


def _board_keys(
    create: Callable[..., Written],
    feed: BoardFeed | None = None,
    board: NativeBoard | None = None,
    **_: Any,
) -> dict[str, Any]:
    return {"keys": getattr(board, "keys", None)}


@with_request(CreateRequest, "Creating a task", context=_board_keys)
def create_task(
    request: CreateRequest,
    create: Callable[..., Written],
    feed: BoardFeed | None = None,
    board: NativeBoard | None = None,
    *,
    dispatch: Dispatcher | None = None,
    entrypoint: Entrypoint | None = None,
    live: Live | None = None,
    accepted: Callable[[], Documents] = dict,
) -> Created:
    """Create the task `request` names: its id, or the refusal raised, which files nothing.

    `blocks` names tasks that gain the new task as a dependency, a Ready one moving to Waiting; a blocked task Done,
    archived, absent or closing a cycle refuses the create, and one whose write fails is named in `unblocked` beside the
    new id.

    A `claim` files the task as held by `session`: a session that may take no task or holds another In Progress, and a
    task no dispatch would take (no Ready lane, or a `status` outside the lanes one takes), refuse the create; otherwise the dispatch is published once the task is filed, for the task actor to pin, and one
    that then fails is named in `unheld`.

    A `request_key` that an earlier send of the create carried answers that send's answer and files nothing, so a
    client that timed out sends the same key again without filing a second task. With no such key held, a task the same
    `session` filed under this title within the last hour answers, and its `blocks` and `claim` are done as asked.
    Otherwise a `title` and `description` an open task already holds refuse the create, naming that task.

    The card appears in its column when the board adapter next reports the task, not on this answer.
    """
    into = Into(create, feed, board, dispatch, entrypoint, live, accepted)
    return _CREATES.run(request.request_key, lambda: create_one(request, into))


def create_one(request: CreateRequest, into: Into) -> Created:
    """File the one task `request` names, as `create_task` does; raises its refusal."""
    return _created(_creates([request], into, None)[0])


class Onto(NamedTuple):
    """What a patch or an archive writes to, and what it is judged against."""

    feed: BoardFeed
    board: NativeBoard
    landed: Callable[[str], bool]
    started: Callable[[str], bool]
    opened: Callable[[str], bool]
    dispatch: Dispatcher | None
    entrypoint: Entrypoint | None
    live: Live | None
    tell: Callable[[str, str], None] | None = None
    """Wakes a task's holder with a reason; None tells nobody."""
    accepted: Callable[[], Documents] = dict
    """The machines an `event` proof may name; none by default, so no event proof is accepted."""


def _reopens(request: TaskPatchRequest, feed: BoardFeed) -> bool:
    """Whether the patch reopens: a `status` back to work with its `reason`, which otherwise goes only with Done. The
    board refuses a task that is not Done."""
    status = request.changes.get("status")
    back = (feed.roles.working, feed.roles.ready)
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
    if "landedBy" in changes:
        with _read_once(task, feed, board):
            return _landed_requested(task, changes["landedBy"], who, feed, board.edit)
    if "seedCleared" in changes:
        with _read_once(task, feed, board):
            return _seed_cleared(task, changes["seedCleared"], who, feed, board.edit)
    if "completed" in changes:
        return _completed(task, feed, board.complete)
    if "retired" in changes:
        return _retired(task, board.retire)
    if changes.get("archived") is True:
        with _read_once(task, feed, board):
            return _archive_one(feed, board.archive, board.edit, task, request.reason or "", who)
    if _reopens(request, feed):
        lane = str(feed.roles.key_of(changes["status"]))
        if who.actor in _SESSIONS and (ask := _request_for(feed.roles, str(feed.roles.done), lane)):
            unarchive = "unarchive it with `changes: {archived: false}`, then " if "archived" in changes else ""
            raise _not_an_edit(task, unarchive + ask)
        if comment or changes.keys() - {"status", "archived"}:
            raise ReopenWithOthers().refused()
        return _reopened(task, str(request.reason), who, feed, board.reopen, onto.landed, onto.opened)
    if "archived" in changes:
        if "status" in changes:
            raise OnlyDoneReopens(task=task, lanes=[str(feed.roles.working), str(feed.roles.ready)]).refused()
        return _restored(task, who, feed, board.restore)
    if (added := _commented(request, task, onto)) is not None:
        return added
    ((field, value), *others) = list(changes.items()) or [("", None)]
    with _read_once(task, feed, board):
        # read before the write: the dependencies it adds are those the task did not wait on
        held = held_task(feed, task, lean=True) if "dependencies" in changes else None
        unread = request.etag is None if isinstance(request, TaskPatchRequestV1) else field not in request.base
        if not others and field in WAITS and unread and request.move_to is None:
            wait = WAITS[field]
            written = park_task(
                task,
                wait,
                value,
                comment,
                who,
                feed,
                board.read,
                board.edit,
                afresh=board.one_row,
            )
        else:
            written = _edited(
                request, task, feed, board, started=onto.started, entrypoint=onto.entrypoint, accepted=onto.accepted
            )
    if held is not None:
        _tell_parked(held, task, changes["dependencies"], who, onto)
    return written


def _tell_parked(agent: dict, task: str, names: list[str], who: Who, onto: Onto) -> None:
    """Tell the running holder of the In Progress `agent` to stop when another writer made its task wait: the task actor
    moves it to Waiting, and no move of its reaches the session. A holder that added the wait knows of it, and a wake
    would resume one that no longer runs."""
    holder = agent.get("assignee") or ""
    if onto.tell is None or onto.live is None or agent["state"] != onto.feed.roles.working:
        return
    if not holder or is_holder(agent, who) or not onto.live(holder):
        return
    before = {name.partition("#")[0].casefold() for name in agent["dependencies"]}
    added = [
        name
        for name in dict.fromkeys(each.partition("#")[0] for each in names)
        if name.casefold() not in before and not (onto.feed.is_done(name) or onto.feed.is_archived(name))
    ]
    if added:
        # the instruction leads, as a wake line cuts a long value
        onto.tell(task, f"Stop work and end your turn: {task} is parked, now waiting on {', '.join(added)}")


@with_request(
    TaskBatchRequest,
    "Writing tasks",
    context=lambda onto, create, **__: {"keys": getattr(onto.board, "keys", None)},
)
def write_tasks(
    request: TaskBatchRequest,
    onto: Onto,
    create: Callable[..., Written],
) -> TasksBatched:
    """File `request.creates` in one write, then run each of `request.patches` as `PATCH /api/tasks/{id}` does in a
    second (`_edit_each`): per item, in order, its route's body or the `error` that refused it. One refusal leaves the
    others written.

    A board set to `cohort_milestone` refuses each create with no `milestone` in a batch of two or more; a create's
    `dependsOnNew` positions name the earlier creates whose new tasks it waits on, and it is refused when one of those
    was. A session claims one task of a batch.
    """
    into = Into(create, onto.feed, onto.board, onto.dispatch, onto.entrypoint, onto.live, onto.accepted)
    return _BATCHES.run(request.request_key, lambda: _batched(request, into, onto))


@with_request(
    TaskPatchRequest,
    "Writing a task",
    context=lambda task, onto: {"keys": getattr(onto.board, "keys", None)},
)
def patch_task(request: TaskPatchRequest, task: str, onto: Onto) -> BaseModel:
    """Change `task` as `PATCH /api/tasks/{id}` says: the body of what the changed fields do."""
    return apply_edit(request, task, onto)
