"""The task records: read, edit, archive, restore, retire and create them."""

import logging
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic import BaseModel
from sqlalchemy.exc import OperationalError

from starpulse.board.model import criteria, readable, write_steps
from starpulse.board.model.acceptance import resolved
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.claims import freezer_session, unfreeze_refusal
from starpulse.board.model.markdown import ARCHIVED_PREFIX, CLOSE_REASON, REQUESTED_BY
from starpulse.board.model.writes import AGENT, OPERATOR, TASK_ACTOR, LaneRequest, Written, requesting
from starpulse.contracts.api.dto.errors import (
    DatabaseLocked,
    EmptyPatch,
    FinalSummaryMissing,
    MoveRequestRefused,
    NoBase,
    NoBlocks,
    NoDispatchEvents,
    NoRecord,
    NotEditable,
    OnlyDoneReopens,
    ReasonWithoutDone,
    Refusal,
    ReopenWithOthers,
    SessionClaimed,
    SkillConflict,
    StaleEdit,
    UnclaimableLane,
    UncreatedRef,
    UnfreezeRefused,
    UnknownMilestone,
    WorkShipped,
)
from starpulse.contracts.api.dto.requests import (
    CREATE_LISTS,
    CREATE_TEXT,
    CreateRequest,
    CreateSpec,
    TaskArchiveOp,
    TaskBatchRequest,
    TaskCreateOp,
    TaskDeleteRequest,
    TaskPatchOp,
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
from starpulse.contracts.classification import ALLOWED
from starpulse.contracts.task_events import FrozenRequest
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.views.application.commands.guard import (
    EDIT_LOCK,
    RELEASED_ASSIGNEE,
    REPLAY_WAIT_S,
    Who,
    batched,
    held_task,
    holder_refusal,
    is_holder,
    not_held,
    record_written,
    taken,
    who_of,
    with_request,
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
from starpulse.views.application.commands.replays import Replays

if TYPE_CHECKING:
    from starpulse.board import NativeBoard

logger = logging.getLogger(__name__)


_REF = "ref:"  # a dependency naming a sibling in the same batch create by its `ref`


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
    task, held, archived, entered = feed.locate(task)
    if not (held or archived) and not feed.wait_replayed(0) and feed.wait_replayed(REPLAY_WAIT_S):
        feed.repin()
        task, held, archived, entered = feed.locate(task)
    archived = not held and archived
    if not held and not archived:
        raise not_held(feed, task)
    reader = read_archived if archived else read
    if (record := reader(task)) is None:
        raise NoRecord(task=task).refused()
    return {
        "id": record.get("uuid") or "",
        "key": task,
        "aliases": record.get("aliases", []),
        "task": task,
        "record": record,
        "archived": archived,
        "entered": entered,
        "done": feed.roles.done,
    }


_REPLAYS = Replays()
#: A batch's keys apart from its ops' keys: an op run under the key its own batch holds would wait on itself.
_BATCHES = Replays()

#: The change that, named alone with no base, adds a wait to the task, by the park reason it is.
_WAITS = {"dependencies": "untilTask", "ask": "operator", "startCriteria": "until"}

#: The edit change that adds a line to the task's notes rather than setting a record field.
_APPEND_NOTES = "appendNotes"
#: The edit change that says why the plan is rewritten, recorded with the `PlanRevised` Event; it is no record field either.
_PLAN_REASON = "planReason"
#: The edit change that is the operator's answer to the stored ask; it meets the ask's criterion and is no record field.
_ANSWER = "answer"


def _spelled(field: str, value: Any, roles: StateRoles) -> Any:
    """`value` as the edit compares it: a status is its State's key, however the page or the board spells it."""
    return roles.keyed(value) if field == "status" and isinstance(value, str) else value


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
    # a status written beside other fields is a move: the machine offers it to `who` or it is refused
    refused = (
        started_refusal(feed, task, lane, started)
        or move_refusal(agent, task, lane, who)
        or asked_refusal(feed, agent, task, lane, who)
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


def _answer_refusal(task: str, answer: Mapping[str, Any] | None, current: Mapping[str, Any]) -> Refusal | None:
    """The refusal of an answer that names an ask the task no longer stores: it must not meet the ask that replaced it."""
    stored = [
        *criteria.asks(current.get("startCriteria") or []),
        *([current["ask"]] if current.get("ask") else []),
    ]
    if (named := (answer or {}).get("ask")) and named not in stored:
        return StaleEdit(answered=task, stale=["ask"], current={"ask": stored}).refused()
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
        todo["startCriteria"] = [
            *stops,
            *(each for each in todo.get("startCriteria", []) if each["kind"] == "pushback"),
        ]
    if _APPEND_NOTES in changes:
        todo[_APPEND_NOTES] = changes[_APPEND_NOTES]
    if _PLAN_REASON in changes and "plan" in todo:
        todo[_PLAN_REASON] = changes[_PLAN_REASON]
    if _ANSWER in changes:
        todo[_ANSWER] = changes[_ANSWER]
    return todo


def _request_move(
    todo: dict[str, Any], comment: str, lane: str, who: Who, *, moved: bool, resume: bool
) -> tuple[str, LaneRequest | None]:
    if not (moved and (who.actor == OPERATOR or resume)):
        return comment, None
    todo.pop("status", None)  # the task actor makes the operator's move from the request
    by = OPERATOR if who.actor == OPERATOR else who.created_by
    return f"Asked to move to {lane}.", LaneRequest("move", by, comment.strip(), lane)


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
    named = {_APPEND_NOTES: "notes", _ANSWER: "startCriteria"}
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
    if not changes and not comment.strip():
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
    if request_to is not None and not (
        who.actor == OPERATOR or (request_to == feed.roles.ready and agent["state"] == feed.roles.waiting)
    ):
        raise MoveRequestRefused().refused()
    if refused := _move_refused(feed, agent, task, lane, who, started=started, reasoned=reasoned, resume=resume):
        raise refused
    if reasoned and agent["state"] != lane:
        closing = f"{CLOSE_REASON} {request.reason}\n{REQUESTED_BY} {who.created_by}"
        comment = "\n".join(filter(None, (closing, comment.strip())))
    if holder_refusal(feed, agent, task, who) is not None and not comment.strip():
        comment = f"Edited by session {who.session}, not the holder: {', '.join(sorted(changes))}"
    write_steps.step("check")
    with EDIT_LOCK, board.one_row(task):  # read afresh: what the stale check compares is what the edit writes over
        write_steps.step("edit_lock")
        if (current := board.read(task)) is None:
            raise NoRecord(task=task).refused()
        if refused := _answer_refusal(task, changes.get(_ANSWER), current):
            raise refused
        # `appendNotes` is no record field: it adds to the notes as they are now, so it has no base to go stale
        fields = {
            field: value for field, value in changes.items() if field not in (_APPEND_NOTES, _PLAN_REASON, _ANSWER)
        }
        if refused := _field_refusal(task, fields, current, base, feed.roles):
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
        if refused := _summary_refusal(feed, agent, task, todo, current):
            raise refused
        comment, asked = _request_move(todo, comment, lane, who, moved=lane != agent["state"], resume=resume)
        if asked is None and request_to is not None:
            asked = LaneRequest("move", who.created_by, comment.strip(), request_to)
        if not todo and not comment.strip():
            return Edited(task=task, changed=[])
        write_steps.step("load")
        written = record_written(feed, task, who, lambda: _edited_as(asked, board.edit, task, todo, comment, who.actor))
    return _edit_reply(task, todo, written)


def _archived(request: TaskDeleteRequest, task: str, feed: BoardFeed, board: NativeBoard) -> Archived:
    """`_archive_one` once per `request_key`: an archive sent again under it writes nothing more."""
    reason, who = request.reason or "", who_of(request)
    with _read_once(task, feed, board):
        return _REPLAYS.run(
            request.request_key, lambda: _archive_one(feed, board.archive, board.edit, task, reason, who)
        )


def _archive_one(
    feed: BoardFeed, archive: Callable[..., Written], edit: Callable[..., Written], task: str, reason: str, who: Who
) -> Archived:
    """Archive one `task` for `delete_task`."""
    if (agent := held_task(feed, task, lean=True)) is None:
        if feed.is_archived(task):
            return Archived(task=task, requested=False)  # a retry of a write that applied
        raise not_held(feed, task)
    requested = who.actor == AGENT and agent["state"] != feed.roles.done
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
    url = f"https://github.com/{landed['repo']}/pull/{landed['number']}"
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
    return criteria.stop_entries(readable.section_items(description, "Stop Conditions"))


def _create_details(request: CreateSpec) -> dict[str, Any]:
    """The filled details of a create, as the board's writer takes them."""
    fields = {field: getattr(request, field) for field in (*CREATE_TEXT, *CREATE_LISTS)}
    details = {field: value for field, value in fields.items() if value}
    details |= {field: getattr(request, field) for field in ALLOWED if getattr(request, field) is not None}
    details["description"] = request.description
    details["startCriteria"] = _stops(request.description)
    if "definitionOfDone" in details:
        details["definitionOfDone"] = [{"text": item, "checked": False} for item in details["definitionOfDone"]]
    return details


class _Into(NamedTuple):
    """What a create files into, and what its `claim` is held to and published through."""

    create: Callable[..., Written]
    feed: BoardFeed | None
    board: NativeBoard | None
    dispatch: Dispatcher | None
    entrypoint: Entrypoint | None
    live: Live | None


def _claim_refusal(session: str, status: str | None, into: _Into) -> Refusal | None:
    """Why `session` may not file a task as held by it, asked before the create so a refused one leaves no task."""
    if into.feed is None or into.dispatch is None:
        return NoDispatchEvents(claim=True).refused()
    roles = into.feed.roles
    if roles.ready is None or (status and roles.key_of(status) not in (roles.ready, roles.attention, roles.working)):
        return UnclaimableLane().refused()
    task = "the new task"
    return claimer_refusal(task, session, False, into.entrypoint, into.live) or holding_refusal(
        into.feed, task, session
    )


def _create(spec: CreateRequest, into: _Into, siblings: Mapping[str, str], cohort: bool = False) -> Created:
    """Create the task `spec` names, in the lane its `status` names or else the board's starting lane, with each
    `ref:<label>` dependency replaced by the id `siblings` holds for the label, then add it to the dependencies of each
    task its `blocks` names, and publish its `claim`; what could not be done once the task was filed is named under
    `unblocked` and `unheld`."""
    who = who_of(spec)
    feed, board = into.feed, into.board
    if spec.claim and (refused := _claim_refusal(who.session, spec.status, into)):
        raise refused
    details = _create_details(spec)
    named = str(details.get("milestone") or "").strip()
    if board is not None and named:
        held = board.read_milestone(named)
        if held is None or held["archived"] or held["id"] != named:  # open, and named by its id
            raise UnknownMilestone(milestone=named).refused()
    write_steps.step("check")
    if "dependencies" in details:
        dependencies = [
            siblings.get(item[len(_REF) :], item) if item.startswith(_REF) else item for item in details["dependencies"]
        ]
        if unresolved := [item for item in dependencies if item.startswith(_REF)]:
            raise UncreatedRef(missing=unresolved).refused()
        details["dependencies"] = dependencies
        if feed is not None and (refused := dependency_refusal(feed, dependencies)):
            raise refused
    if spec.blocks:
        if feed is None or board is None:
            raise NoBlocks().refused()
        if refused := blocks_refusal(feed, spec.blocks, details.get("dependencies", [])):
            raise refused
    write_steps.step("dependencies")
    # the id is the writer's to choose, so the lane is recorded under the id the write returns
    extra = {"cohort": True} if cohort else {}
    try:
        written = record_written(
            feed,
            None,
            who,
            lambda: into.create(spec.title, {**details, "created_by": who.created_by}, actor=who.actor, **extra),
        )
    except OperationalError as error:
        if "database is locked" not in str(error):
            raise
        # `lock_holders` names a migrate holding it
        raise DatabaseLocked(holders=list(error.detail)).refused() from error
    if not written.ok:
        raise SkillConflict(error=written.output, skill=written.skill).refused()
    left: dict[str, Any] = {}  # what could not be done: a field the answer omits when nothing was
    blocks = spec.blocks if feed is not None and board is not None else None
    if blocks:
        if unblocked := block_tasks(feed, written.output, blocks, who, board.read, board.edit):
            left["unblocked"] = unblocked
        write_steps.step("blocks")
    if spec.claim and feed is not None:
        try:
            dispatch_task(written.output, who.session, "", feed, into.dispatch, False, into.entrypoint, into.live)
        except Refusal as refused:
            left["unheld"] = refused.model.error
        write_steps.step("dispatch")
    return Created(task=written.output, **left)


def _batched(ops: list[TaskCreateOp | TaskPatchOp | TaskArchiveOp], into: _Into, onto: Onto) -> TasksBatched:
    siblings: dict[str, str] = {}
    claimed: set[str] = set()
    cohort = sum(isinstance(op, TaskCreateOp) for op in ops) > 1

    def applied(op: TaskCreateOp | TaskPatchOp | TaskArchiveOp) -> BaseModel:
        if isinstance(op, TaskPatchOp):
            return _patch(op, onto.feed.locate(op.task)[0], onto)
        if isinstance(op, TaskArchiveOp):
            task = onto.feed.locate(op.task)[0]
            return _archived(op, task, onto.feed, onto.board)
        if op.claim and op.session in claimed:
            raise SessionClaimed(session=str(op.session)).refused()
        made = _REPLAYS.run(op.request_key, lambda: _create(op, into, siblings, cohort=cohort))
        if op.ref:
            siblings[op.ref] = made.task
        if op.claim and made.unheld is None:
            claimed.add(str(op.session))
        return made

    return TasksBatched(results=batched(ops, applied))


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
) -> Created:
    """Create the task `request` names: its id, or the refusal raised, which files nothing.

    `blocks` names tasks that gain the new task as a dependency, a Ready one moving to Waiting; a blocked task Done,
    archived, absent or closing a cycle refuses the create, and one whose write fails is named in `unblocked` beside the
    new id.

    A `claim` files the task as held by `session`: a session that may take no task or holds another In Progress, and a
    task no dispatch would take (no Ready lane, or a `status` outside the lanes one takes), refuse the create; otherwise the dispatch is published once the task is filed, for the task actor to pin, and one
    that then fails is named in `unheld`.

    A `request_key` that an earlier send of the create carried answers that send's answer and files nothing, so a
    client that timed out sends the same key again without filing a second task.

    The card appears in its column when the board adapter next reports the task, not on this answer.
    """
    into = _Into(create, feed, board, dispatch, entrypoint, live)
    return _REPLAYS.run(request.request_key, lambda: _create(request, into, {}))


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


def _reopens(request: TaskPatchRequest, feed: BoardFeed) -> bool:
    """Whether the patch reopens: a `status` back to work with its `reason`, which otherwise goes only with Done. The
    board refuses a task that is not Done."""
    status = request.changes.get("status")
    back = (feed.roles.working, feed.roles.ready)
    return request.reason is not None and status is not None and feed.roles.key_of(status) in back


def _patch(request: TaskPatchRequest, task: str, onto: Onto) -> BaseModel:
    """`_patched` once per `request_key`: an edit sent again under it answers the first send's body."""
    return _REPLAYS.run(request.request_key, lambda: _patched(request, task, onto))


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
    if "frozen" in changes:
        with _read_once(task, feed, board):
            return _freeze_requested(task, changes["frozen"], who, feed, board.edit, onto.started, onto.live)
    if "landedBy" in changes:
        with _read_once(task, feed, board):
            return _landed_requested(task, changes["landedBy"], who, feed, board.edit)
    if "completed" in changes:
        return _completed(task, feed, board.complete)
    if "retired" in changes:
        return _retired(task, board.retire)
    if _reopens(request, feed):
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
        if not others and field in _WAITS and field not in request.base:
            wait = _WAITS[field]
            written = park_task(task, wait, value, comment, who, feed, board.read, board.edit, afresh=board.one_row)
        else:
            written = _edited(request, task, feed, board, started=onto.started, entrypoint=onto.entrypoint)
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
    if holder in ("", RELEASED_ASSIGNEE) or is_holder(agent, who) or not onto.live(holder):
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
    """Run each op of `request.ops` as its own route does: one result per op, in order, that route's body or
    the `error` that refused it. One refusal leaves the others written.

    A board set to `cohort_milestone` refuses each create with no `milestone` in a batch of two or more; a create naming
    a `ref:<label>` dependency on an earlier create's `ref` gets that one's new id, and is refused when that one was. A
    session claims one task of a batch.
    """
    into = _Into(create, onto.feed, onto.board, onto.dispatch, onto.entrypoint, onto.live)
    return _BATCHES.run(request.request_key, lambda: _batched(request.ops, into, onto))


@with_request(
    TaskPatchRequest,
    "Writing a task",
    context=lambda task, onto: {"keys": getattr(onto.board, "keys", None)},
)
def patch_task(request: TaskPatchRequest, task: str, onto: Onto) -> BaseModel:
    """Change `task` as `PATCH /api/tasks/{id}` says: the body of what the changed fields do."""
    return _patch(request, task, onto)


@with_request(TaskDeleteRequest, "Archiving a task")
def delete_task(request: TaskDeleteRequest, task: str, feed: BoardFeed, board: NativeBoard) -> Archived:
    """Archive `task` as `DELETE /api/tasks/{id}` says."""
    return _archived(request, task, feed, board)
