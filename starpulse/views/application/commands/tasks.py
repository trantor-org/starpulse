"""The task records: read, edit, archive, restore, retire and create them."""

import contextlib
import logging
import re
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from sqlalchemy.exc import OperationalError

from starpulse.board.adapters.search import EmbeddingError
from starpulse.board.model import criteria
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.claims import freezer_session, unfreeze_refusal
from starpulse.board.model.markdown import (
    ARCHIVE_REQUEST,
    CLOSE_REASON,
    FREEZE_REQUEST,
    MOVE_REQUEST,
    REQUESTED_BY,
    UNFREEZE_REQUEST,
)
from starpulse.board.model.seam import (
    AGENT,
    OPERATOR,
    TASK_ACTOR,
    Board,
    TaskArchiver,
    TaskCompleter,
    TaskCreator,
    TaskEditor,
    TaskReader,
    TaskReopener,
    TaskRestorer,
    TaskRetirer,
)
from starpulse.contracts.api.dto.requests import (
    CREATE_LISTS,
    CREATE_TEXT,
    CreateRequest,
    CreateSpec,
    EditRequest,
    TaskBatchRequest,
    TaskCreateOp,
    TaskDeleteRequest,
    TaskPutRequest,
)
from starpulse.contracts.classification import ALLOWED
from starpulse.contracts.operator_ask import fallback_ask, in_description, paragraph_in
from starpulse.machine_engine.model.board_lanes import lane_id
from starpulse.views.application.commands.duplicates import Duplicates, Linked, duplicate_search
from starpulse.views.application.commands.guard import (
    EDIT_LOCK,
    REPLAY_WAIT_S,
    Who,
    held_task,
    holder_refusal,
    not_held,
    record_written,
    who_of,
    with_request,
)
from starpulse.views.application.commands.lifecycle import block_tasks, blocks_refusal, park_task
from starpulse.views.application.commands.moves import (
    Dispatcher,
    Entrypoint,
    Live,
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

logger = logging.getLogger(__name__)


_REF = "ref:"  # a dependency naming a sibling in the same batch create by its `ref`
#: Sections the board writes into a description itself: never a brief field, kept when an edit renders a brief again.
_BOARD_SECTIONS = (
    "Needs attention",
    "Operator decision",
    "Start Criteria",
    "Retired Start Criteria",
    "Gate behind bug",
)
_SECTION_HEADING = re.compile(r"^## +(.*?)[ \r]*$", re.MULTILINE)


def _board_sections(description: str, names: tuple[str, ...] = _BOARD_SECTIONS) -> str:
    found = list(_SECTION_HEADING.finditer(description))
    kept = [
        description[match.start() : found[i + 1].start() if i + 1 < len(found) else len(description)].strip()
        for i, match in enumerate(found)
        if match[1] in names
    ]
    return "\n\n".join(kept)


def task_record(
    feed: BoardFeed, read: TaskReader, task: str, read_archived: TaskReader
) -> tuple[int, dict[str, Any]]:
    """The full record of `task` from the board's reader: the HTTP status and JSON body.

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
        return not_held(feed, task)
    reader = read_archived if archived else read
    if (record := reader(task)) is None:
        return 404, {"error": f"{task} has no record to read"}
    return 200, {"id": record.get("uuid") or "", "key": task, "aliases": record.get("aliases", []), "task": task, "record": record, "archived": archived, "entered": entered, "done": feed.roles.done}


_REPLAYS = Replays()
#: A batch's keys apart from its ops' keys: an op run under the key its own batch holds would wait on itself.
_BATCHES = Replays()

#: The edit change that adds a line to the task's notes rather than setting a record field.
_APPEND_NOTES = "appendNotes"
#: The edit change that says why the plan is rewritten, recorded with the `PlanRevised` Event; it is no record field either.
_PLAN_REASON = "planReason"


def _spelled(field: str, value: Any) -> Any:
    """`value` as the edit compares it: a status is its lane, however the page or the board spells it."""
    return lane_id(value) if field == "status" and isinstance(value, str) else value


def _edited(
    request: EditRequest,
    feed: BoardFeed,
    read: TaskReader,
    edit: TaskEditor,
    *,
    started: Callable[[str], bool],
    entrypoint: Entrypoint | None = None,
) -> tuple[int, dict[str, Any]]:
    """One edit, as `put_task` runs it.

    `base` holds the value each changed field had when the page read the task. The edit is refused 409 when any
    changed field's current value differs, naming those fields with their current values, so another writer's
    change is never overwritten; fields the edit does not touch may differ. The writer refuses a whole edit or
    writes all of it, and its refusal carries the skill that satisfies it. `changes` may also hold `appendNotes`, text
    added to the end of the notes as they are when the write lands: it needs no base and is reported as `notes`; and
    `planReason`, why the plan changes, which a plan rewritten after work began needs and which has no base either. A
    non-blank `comment` is written even when every change already holds, which reports no changed field: a client
    that can only name a field to comment on sends the one it leaves as it is.
    """
    task, base, changes, comment = request.task, request.base, request.changes, request.comment or ""
    if not changes and not comment.strip():
        return 400, {
            "error": 'an edit needs {"task": "TASK-N", "base": {...}, "changes": {...}, "comment": "<optional>"}'
        }
    who = who_of(request)
    if (agent := held_task(feed, task)) is None:
        return not_held(feed, task)
    lane = lane_id(str(changes["status"])) if "status" in changes else agent["state"]
    # a project thread hands a started Waiting task back as a move request: the task actor resumes its session, never this one
    resume = lane == feed.roles.working and agent["state"] == feed.roles.waiting and is_remote_control(who.session, entrypoint) and started(task)
    if request.reason is not None:  # a reasoned close: skips the writers, never the holder's, recorded like a freeze
        if lane != feed.roles.done:
            return 400, {"error": "a reason goes only with a move to Done"}
        if agent["state"] != lane:  # a close sent again to a task already Done holds, like any move to its own lane
            if (refused := close_refusal(feed, agent, task, who)) is not None:
                return refused
            comment = "\n".join(filter(None, (f"{CLOSE_REASON} {request.reason}\n{REQUESTED_BY} {who.created_by}", comment.strip())))
    elif lane != agent["state"] and not resume and (refused := started_refusal(feed, task, lane, started) or move_refusal(agent, task, lane, who) or holder_refusal(feed, agent, task, who)) is not None:
        # a status written beside other fields is a move: the machine offers it to `who` or it is refused
        closes = lane == feed.roles.done and close_refusal(feed, agent, task, who) is None
        return done_hint(refused, task) if closes else refused
    if holder_refusal(feed, agent, task, who) is not None and not comment.strip():
        comment = f"Edited by session {who.session}, not the holder: {', '.join(sorted(changes))}"
    with EDIT_LOCK:
        if (current := read(task)) is None:
            return 404, {"error": f"{task} has no record to read"}
        if (brief := changes.get("brief")) is not None:
            if "description" in changes:
                return 400, {"error": "an edit names a brief or a description, not both"}
            follows = changes.get("follows", current.get("follows")) or None
            text = current.get("description") or ""
            kept = _board_sections(text)
            changes = {
                **{field: value for field, value in changes.items() if field != "brief"},
                "description": f"{brief.render(follows)}\n\n{kept}" if kept else brief.render(follows),
            }
        # `appendNotes` is no record field: it adds to the notes as they are now, so it has no base to go stale
        fields = {field: value for field, value in changes.items() if field not in (_APPEND_NOTES, _PLAN_REASON)}
        for field in fields:
            if field not in current:
                return 400, {"error": f"{field} is not an editable field of {task}"}
            if field not in base:
                return 400, {"error": f"the edit has no base for {field}"}
        if stale := [field for field in fields if _spelled(field, current[field]) != _spelled(field, base[field])]:
            return 409, {
                "error": f"{task} changed since it was opened: {', '.join(stale)}",
                "stale": stale,
                "current": {field: current[field] for field in stale},
            }
        todo = {field: value for field, value in fields.items() if value != current[field]}
        held = [each for each in current.get("startCriteria") or [] if each.get("gate") == "stop"]
        if brief is not None and (stops := criteria.stop_entries(brief.stop_conditions)) != held:
            todo["startCriteria"] = stops
        if "description" in todo and lane == feed.roles.attention:
            written = str(todo["description"])
            in_lane = agent["state"] == lane  # a move in drops an old section; a rewrite in the lane keeps it
            if in_lane and "Needs attention" not in _SECTION_HEADING.findall(written):
                held_ask = _board_sections(current.get("description") or "", ("Needs attention",))
                written = todo["description"] = f"{written}\n\n{held_ask}".strip()
            asked = in_description(written) or (fallback_ask(" ".join(paragraph.split())) if (paragraph := paragraph_in(written)) else None)
            if asked != current.get("ask"):
                todo["ask"] = asked  # a follow-up ask rewrites the section the stored ask renders as, so the field follows it
        if (who.actor == OPERATOR or resume) and lane != agent["state"]:  # the task actor makes the operator's move from the request
            todo.pop("status", None)
            comment = f"{MOVE_REQUEST} {lane}. {comment.strip()}".strip()
        if _APPEND_NOTES in changes:
            todo[_APPEND_NOTES] = changes[_APPEND_NOTES]
        if _PLAN_REASON in changes and "plan" in todo:
            todo[_PLAN_REASON] = changes[_PLAN_REASON]
        if not todo and not comment.strip():
            return 200, {"task": task, "changed": []}
        from starpulse.board.adapters.task_history import break_glass  # noqa: PLC0415 - the database stack loads when a store does

        with break_glass() if request.break_glass else contextlib.nullcontext():
            written = record_written(feed, task, who, lambda: edit(task, todo, comment, actor=who.actor))
    if not written.ok:
        return 409, {"error": written.output, "skill": written.skill}
    changed = ("notes" if field == _APPEND_NOTES else field for field in todo if field != _PLAN_REASON)
    return 200, {
        "task": task,
        "changed": list(dict.fromkeys(changed)),
        **({"advice": written.advice} if written.advice else {}),
        **({"warnings": list(written.warnings)} if written.warnings else {}),
    }


def _archive_one(
    feed: BoardFeed, archive: TaskArchiver, edit: TaskEditor, task: str, reason: str, who: Who
) -> tuple[int, dict[str, Any]]:
    """Archive one `task` for `delete_task`: the HTTP status and JSON body it answers."""
    if (agent := held_task(feed, task)) is None:
        if feed.is_archived(task):
            return 200, {"task": task, "requested": False}  # a retry of a write that applied
        return not_held(feed, task)
    requested = who.actor == AGENT and agent["state"] != feed.roles.done
    if requested:
        written = record_written(
            feed, task, who, lambda: edit(task, {}, f"{ARCHIVE_REQUEST} {reason.strip()}".strip(), actor=who.actor)
        )
    else:
        written = record_written(feed, task, who, lambda: archive(task, reason, actor=who.actor))
    if not written.ok:
        return 409, {"error": written.output, "skill": written.skill}
    return 200, {"task": task, "requested": requested}


def _completed(task: str, feed: BoardFeed, complete: TaskCompleter) -> tuple[int, dict[str, Any]]:
    if held_task(feed, task) is None:
        return not_held(feed, task)
    written = complete(task)
    if not written.ok:
        return 409, {"error": written.output, "skill": written.skill}
    return 200, {"task": task}


def _unconfirmed(frozen: Mapping[str, Any], live: Live | None) -> bool:
    """Whether the harness no longer confirms the freezing session running: the task actor rechecks it before it lifts."""
    return bool(session := freezer_session(frozen)) and live is not None and not live(session)


def _freeze_requested(
    task: str, request: TaskPutRequest, who: Who, feed: BoardFeed, edit: TaskEditor, started: Callable[[str], bool], live: Live | None
) -> tuple[int, dict[str, Any]]:
    """Record a request that the task actor freeze `task`, or lift its freeze: the actor alone writes `frozen`."""
    if (agent := held_task(feed, task)) is None:
        return not_held(feed, task)
    freezing = request.freeze is not None
    first = f"{FREEZE_REQUEST} {request.freeze}" if freezing else UNFREEZE_REQUEST
    by = OPERATOR if who.actor == OPERATOR else who.created_by
    frozen = agent.get("frozen")
    if not freezing and frozen and (refusal := unfreeze_refusal(task, frozen, by, started=started(task), gone=_unconfirmed(frozen, live))):
        return 409, {"error": refusal}
    comment = f"{first}\n{REQUESTED_BY} {by}"
    written = record_written(feed, task, who, lambda: edit(task, {}, comment, actor=who.actor))
    if not written.ok:
        return 409, {"error": written.output, "skill": written.skill}
    return 200, {"task": task, "request": "freeze" if freezing else "unfreeze"}


def _restored(task: str, who: Who, feed: BoardFeed, restore: TaskRestorer) -> tuple[int, dict[str, Any]]:
    written = record_written(feed, task, who, lambda: restore(task))
    if not written.ok:
        return 409, {"error": written.output, "skill": written.skill}
    return 200, {"task": task}


def _dispatched(
    task: str,
    request: TaskPutRequest,
    feed: BoardFeed,
    dispatch: Dispatcher | None,
    started: bool,
    entrypoint: Entrypoint | None,
    live: Live | None,
) -> tuple[int, dict[str, Any]]:
    """The dispatch an `assignee` change names: it stands alone, and names the session to pin."""
    session = request.changes["assignee"]
    if set(request.changes) != {"assignee"} or not isinstance(session, str) or not session.strip():
        return 400, {"error": "a dispatch changes only `assignee`, to the session to pin"}
    replaces = request.base.get("assignee")
    replaces = replaces if isinstance(replaces, str) else ""
    return dispatch_task(
        task, session, replaces, feed, dispatch, started, entrypoint, live, rebind=bool(request.rebind)
    )


def _reopened(
    task: str,
    reason: str,
    who: Who,
    feed: BoardFeed,
    reopen: TaskReopener,
    landed: Callable[[str], bool],
    opened: Callable[[str], bool],
) -> tuple[int, dict[str, Any]]:
    if landed(task):
        return 409, {"error": f"{task} has a merged pull request: its work shipped"}
    who = who._replace(actor=TASK_ACTOR) if who.actor == AGENT else who
    written = record_written(feed, task, who, lambda: reopen(task, reason, actor=who.actor, ready=opened(task)))
    if not written.ok:
        return 409, {"error": written.output, "skill": written.skill}
    return 200, {"task": task}


def _taken_over(task: str, take_over: Callable[[str], bool] | None, feed: BoardFeed) -> tuple[int, dict[str, Any]]:
    if take_over is None:
        return 404, {"error": "this instance runs no task workflows"}
    if not take_over(task):
        return 409, {"error": f"{task} has no running workflow to take over"}
    feed.record_take_over(task)
    return 200, {"task": task}


def _retired(task: str, retire: TaskRetirer) -> tuple[int, dict[str, Any]]:
    written = retire(task)
    if not written.ok:
        return 409, {"error": written.output, "skill": written.skill}
    return 200, {"task": task}


def _create_details(request: CreateSpec) -> dict[str, Any]:
    """The filled details of a create, as the board's writer takes them."""
    fields = {field: getattr(request, field) for field in (*CREATE_TEXT, *CREATE_LISTS)}
    details = {field: value for field, value in fields.items() if value}
    details |= {field: getattr(request, field) for field in ALLOWED if getattr(request, field) is not None}
    details["description"] = request.brief.render(request.follows)
    details["startCriteria"] = criteria.stop_entries(request.brief.stop_conditions)
    if request.members:
        details["members"] = request.members
    if "definitionOfDone" in details:
        details["definitionOfDone"] = [{"text": item, "checked": False} for item in details["definitionOfDone"]]
    return details


def _searched(
    spec: CreateSpec, who: Who, details: dict[str, Any], duplicates: Duplicates | None
) -> tuple[int, dict[str, Any]] | str | None:
    """The duplicate search of the create `spec` names: its record, which `details` then carries as `duplicate_search`,
    or the refusal; None when the create is no search's to judge.

    An agent's create names queries, or a `duplicateSearch` it was given, or a `source` the board holds one task for;
    one with none is refused, since the guard on its resolution has no candidates to hold it to.
    """
    queries = spec.duplicateQueries or []
    if not queries and not spec.source:
        if duplicates is not None and who.actor == AGENT and not spec.duplicateSearch:
            return 409, {"error": "a create names `duplicateQueries` (`--duplicate-search-queries` on `starpulse task create`): words to search the board for a task that does this work"}
        return None
    if duplicates is None:
        if queries:
            return 409, {"error": "this server keeps no search index, so it cannot search for a duplicate"}
        return None
    text = "\n".join([spec.title, details["description"], *details.get("references", [])])
    try:
        record = duplicate_search(duplicates, queries, text, source=spec.source or "")
    except Linked as linked:
        return 409, {"error": f"LINKED {linked}; not filing a second task for the work an open task carries"}
    except EmbeddingError as exc:
        return 409, {"error": f"the duplicate search failed: {type(exc).__name__}: {exc}"}
    return record


class _Into(NamedTuple):
    """What a create files into, and what its `claim` is held to and published through."""

    create: TaskCreator
    feed: BoardFeed | None
    duplicates: Duplicates | None
    board: Board | None
    dispatch: Dispatcher | None
    entrypoint: Entrypoint | None
    live: Live | None


def _claim_refusal(session: str, status: str | None, into: _Into) -> tuple[int, dict[str, str]] | None:
    """Why `session` may not file a task as held by it, asked before the create so a refused one leaves no task."""
    if into.feed is None or into.dispatch is None:
        return 501, {"error": "this deployment publishes no dispatch events, so a create takes no claim"}
    roles = into.feed.roles
    if roles.ready is None or (status and lane_id(status) not in (roles.ready, roles.attention, roles.working)):
        return 409, {
            "error": "a claim takes a task filed Ready, Needs attention or In Progress, on a board with a Ready lane"
        }
    task = "the new task"
    return claimer_refusal(task, session, False, into.entrypoint, into.live) or holding_refusal(
        into.feed, task, session
    )


def _create(
    spec: CreateRequest, into: _Into, siblings: Mapping[str, str], cohort: bool = False
) -> tuple[int, dict[str, Any]]:
    """Create the task `spec` names, in the lane its `status` names or else the board's starting lane, with each
    `ref:<label>` dependency replaced by the id `siblings` holds for the label, then add it to the dependencies of each
    task its `blocks` names, and publish its `claim`; what could not be done once the task was filed is named under
    `unblocked` and `unheld`."""
    who = who_of(spec)
    feed, board = into.feed, into.board
    if spec.claim and (refused := _claim_refusal(who.session, spec.status, into)):
        return refused
    details = _create_details(spec)
    searched = _searched(spec, who, details, into.duplicates)
    if isinstance(searched, tuple):
        return searched
    if searched:
        details["duplicateSearch"] = searched
    if "dependencies" in details:
        dependencies = [
            siblings.get(item[len(_REF) :], item) if item.startswith(_REF) else item for item in details["dependencies"]
        ]
        if unresolved := [item for item in dependencies if item.startswith(_REF)]:
            return 409, {"error": f"depends on {', '.join(unresolved)}, which no earlier task in the batch created"}
        details["dependencies"] = dependencies
    if spec.blocks:
        if feed is None or board is None:
            return 409, {"error": "this board takes no blocks: it has no feed to check the blocked tasks against"}
        if refused := blocks_refusal(feed, spec.blocks, details.get("dependencies", [])):
            return refused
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
        return 503, {"error": "the database is locked; send the create again"}
    if not written.ok:
        return 409, {
            "error": written.output,
            "skill": written.skill,
            **({"duplicateSearch": searched} if searched else {}),
        }
    answer: dict[str, Any] = {"task": written.output}
    blocks = spec.blocks if feed is not None and board is not None else None
    if blocks and (unblocked := block_tasks(feed, written.output, blocks, who, board.read, board.edit)):
        answer["unblocked"] = unblocked
    if spec.claim and feed is not None:
        status, body = dispatch_task(
            written.output, who.session, "", feed, into.dispatch, False, into.entrypoint, into.live
        )
        if status != 200:
            answer["unheld"] = body["error"]
    return 201, answer


def _batched(ops: list[TaskCreateOp], into: _Into) -> tuple[int, dict[str, Any]]:
    siblings: dict[str, str] = {}
    claimed: set[str] = set()
    results = []
    for op in ops:
        if op.claim and op.session in claimed:
            status, body = (
                409,
                {"error": f"a session claims one task: an earlier op of this batch claimed one for {op.session}"},
            )
        else:
            status, body = _REPLAYS.run(op.request_key, lambda op=op: _create(op, into, siblings, cohort=len(ops) > 1))
        if status == 201:
            if op.ref:
                siblings[op.ref] = body["task"]
            if op.claim and "unheld" not in body:
                claimed.add(str(op.session))
        results.append(body)
    return 200, {"results": results}


def _board_keys(
    create: TaskCreator,
    feed: BoardFeed | None = None,
    duplicates: Duplicates | None = None,
    board: Board | None = None,
    **_: Any,
) -> dict[str, Any]:
    return {"keys": getattr(board, "keys", None)}


@with_request(CreateRequest, "Creating a task", context=_board_keys)
def create_task(
    request: CreateRequest,
    create: TaskCreator,
    feed: BoardFeed | None = None,
    duplicates: Duplicates | None = None,
    board: Board | None = None,
    *,
    dispatch: Dispatcher | None = None,
    entrypoint: Entrypoint | None = None,
    live: Live | None = None,
) -> tuple[int, dict[str, Any]]:
    """Create the task `request` names: 201 with the new task's id, or the refusal, which files nothing.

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
    into = _Into(create, feed, duplicates, board, dispatch, entrypoint, live)
    return _REPLAYS.run(request.request_key, lambda: _create(request, into, {}))


@with_request(TaskBatchRequest, "Creating tasks", context=_board_keys)
def create_tasks(
    request: TaskBatchRequest,
    create: TaskCreator,
    feed: BoardFeed | None = None,
    duplicates: Duplicates | None = None,
    board: Board | None = None,
    *,
    dispatch: Dispatcher | None = None,
    entrypoint: Entrypoint | None = None,
    live: Live | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run each create of `request.ops` as `create_task` does: 200 with one result per op, in order, the new `task` id
    or the `error` that refused it. One refusal leaves the others created.

    A board set to `cohort_milestone` refuses each op with no `milestone` in a batch of two or more; an op naming a
    `ref:<label>` dependency on an earlier op's `ref` gets that op's new id, and is refused when that op was. A session
    claims one task of a batch.
    """
    into = _Into(create, feed, duplicates, board, dispatch, entrypoint, live)
    return _BATCHES.run(request.request_key, lambda: _batched(request.ops, into))


@with_request(TaskPutRequest, "Writing a task", context=lambda task, feed, board, *_, **__: {"keys": getattr(board, "keys", None)})
def put_task(
    request: TaskPutRequest,
    task: str,
    feed: BoardFeed,
    board: Board,
    take_over: Callable[[str], bool] | None,
    landed: Callable[[str], bool],
    *,
    started: Callable[[str], bool],
    opened: Callable[[str], bool] = lambda _: False,
    dispatch: Dispatcher | None = None,
    entrypoint: Entrypoint | None = None,
    live: Live | None = None,
) -> tuple[int, dict[str, Any]]:
    """Write `task` as `PUT /api/tasks/{id}` says: the HTTP status and JSON body of the verb the body names.

    `reopen` reopens the Done task, into Ready when an `opened` pull request cites it, else In Progress;
    `completed: true` completes it, `archived: false` restores it, `retired: true` retires the finished task, which
    the board's writer refuses (409, with its reason) while it is open, `interactive: true` takes it over, `park`
    parks it and `freeze` or `unfreeze` records the request the task actor carries out; a change that names only an
    `assignee` dispatches that session to the task, its `base` assignee the holder it replaces; any other body is an
    edit over its `base`.
    """
    who = who_of(request)
    if request.park is not None:
        return park_task(task, request.park, request.comment or "", who, feed, board.read, board.edit)
    if request.freeze is not None or request.unfreeze is not None:
        return _freeze_requested(task, request, who, feed, board.edit, started, live)
    if request.reopen is not None:
        return _reopened(task, request.reopen, who, feed, board.reopen, landed, opened)
    if request.completed is not None:
        return _completed(task, feed, board.complete)
    if request.archived is not None:
        return _restored(task, who, feed, board.restore)
    if request.retired is not None:
        return _retired(task, board.retire)
    if request.interactive is not None:
        return _taken_over(task, take_over, feed)
    if "assignee" in request.changes:
        return _dispatched(task, request, feed, dispatch, started(task), entrypoint, live)
    edit = EditRequest.model_validate(
        {
            "task": task,
            "base": request.base,
            "changes": request.changes,
            "comment": request.comment,
            "breakGlass": request.break_glass,
            "request_key": request.request_key,
            "actor": request.actor,
            "session": request.session,
            "harness": request.harness,
            "reason": request.reason,
        },
        context={"keys": getattr(board, "keys", None)},
    )
    return _REPLAYS.run(request.request_key, lambda: _edited(edit, feed, board.read, board.edit, started=started, entrypoint=entrypoint))


@with_request(TaskDeleteRequest, "Archiving a task")
def delete_task(
    request: TaskDeleteRequest, task: str, feed: BoardFeed, board: Board
) -> tuple[int, dict[str, Any]]:
    """Archive `task` as `DELETE /api/tasks/{id}` says."""
    return _archive_one(feed, board.archive, board.edit, task, request.reason or "", who_of(request))
