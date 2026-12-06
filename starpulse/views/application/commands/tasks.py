"""The task records: read, edit, archive, restore, retire and create them."""

import logging
import re
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from pydantic import BaseModel
from sqlalchemy.exc import OperationalError

from starpulse.board.adapters.search import EmbeddingError
from starpulse.board.model import criteria, write_steps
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
    Written,
)
from starpulse.contracts.api.dto.errors import Refusal, refusal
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
    Dispatched,
    Edited,
    FreezeRequested,
    Reopened,
    Restored,
    Retired,
    TasksBatched,
)
from starpulse.contracts.classification import ALLOWED
from starpulse.contracts.operator_ask import fallback_ask, in_description, paragraph_in
from starpulse.contracts.task_events import FrozenEdit
from starpulse.machine_engine.model.board_lanes import lane_id
from starpulse.views.application.commands.duplicates import Duplicates, Linked, duplicate_search
from starpulse.views.application.commands.guard import (
    EDIT_LOCK,
    REPLAY_WAIT_S,
    Who,
    batched,
    held_task,
    holder_refusal,
    not_held,
    record_written,
    taken,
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


def task_record(feed: BoardFeed, read: TaskReader, task: str, read_archived: TaskReader) -> dict[str, Any]:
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
        raise refusal(404, {"error": f"{task} has no record to read"})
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
_WAITS = {"dependencies": "untilTask", "needsAttention": "operator", "startCriteria": "until"}

#: The edit change that adds a line to the task's notes rather than setting a record field.
_APPEND_NOTES = "appendNotes"
#: The edit change that says why the plan is rewritten, recorded with the `PlanRevised` Event; it is no record field either.
_PLAN_REASON = "planReason"


def _spelled(field: str, value: Any) -> Any:
    """`value` as the edit compares it: a status is its lane, however the page or the board spells it."""
    return lane_id(value) if field == "status" and isinstance(value, str) else value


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
            return refusal(400, {"error": "a reason goes only with a move to Done"})
        # a close sent again to a task already Done holds, like any move to its own lane
        return close_refusal(feed, agent, task, who) if agent["state"] != lane else None
    if lane == agent["state"] or resume:
        return None
    # a status written beside other fields is a move: the machine offers it to `who` or it is refused
    refused = (
        started_refusal(feed, task, lane, started)
        or move_refusal(agent, task, lane, who)
        or holder_refusal(feed, agent, task, who)
    )
    if refused is None:
        return None
    closes = lane == feed.roles.done and close_refusal(feed, agent, task, who) is None
    return done_hint(refused, task) if closes else refused


def _expanded_brief(changes: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    follows = changes.get("follows", current.get("follows")) or None
    rendered = changes["brief"].render(follows)
    kept = _board_sections(current.get("description") or "")
    return {
        **{field: value for field, value in changes.items() if field != "brief"},
        "description": f"{rendered}\n\n{kept}" if kept else rendered,
    }


def _field_refusal(
    task: str, fields: Mapping[str, Any], current: Mapping[str, Any], base: Mapping[str, Any]
) -> Refusal | None:
    for field in fields:
        if field not in current:
            return refusal(400, {"error": f"{field} is not an editable field of {task}"})
        if field not in base:
            return refusal(400, {"error": f"the edit has no base for {field}"})
    if stale := [field for field in fields if _spelled(field, current[field]) != _spelled(field, base[field])]:
        changed = f"{task} changed since it was opened: {', '.join(stale)}"
        return refusal(409, {"error": changed, "stale": stale, "current": {field: current[field] for field in stale}})
    return None


def _asked(todo: Mapping[str, Any], current: Mapping[str, Any], *, in_lane: bool) -> dict[str, Any]:
    written = str(todo["description"])
    changed: dict[str, Any] = {}
    # a move in drops an old section; a rewrite in the lane keeps it
    if in_lane and "Needs attention" not in _SECTION_HEADING.findall(written):
        held_ask = _board_sections(current.get("description") or "", ("Needs attention",))
        written = changed["description"] = f"{written}\n\n{held_ask}".strip()
    asked = in_description(written) or (
        fallback_ask(" ".join(paragraph.split())) if (paragraph := paragraph_in(written)) else None
    )
    if asked != current.get("ask"):
        changed["ask"] = (
            asked  # a follow-up ask rewrites the section the stored ask renders as, so the field follows it
        )
    return changed


def _changed(
    fields: Mapping[str, Any],
    changes: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    brief: Any,
    attention: bool,
    in_lane: bool,
) -> dict[str, Any]:
    todo = {field: value for field, value in fields.items() if value != current[field]}
    held = [each for each in current.get("startCriteria") or [] if each.get("gate") == "stop"]
    if brief is not None and (stops := criteria.stop_entries(brief.stop_conditions)) != held:
        todo["startCriteria"] = stops
    if "description" in todo and attention:
        todo.update(_asked(todo, current, in_lane=in_lane))
    if _APPEND_NOTES in changes:
        todo[_APPEND_NOTES] = changes[_APPEND_NOTES]
    if _PLAN_REASON in changes and "plan" in todo:
        todo[_PLAN_REASON] = changes[_PLAN_REASON]
    return todo


def _request_move(todo: dict[str, Any], comment: str, lane: str, who: Who, *, moved: bool, resume: bool) -> str:
    if not (moved and (who.actor == OPERATOR or resume)):
        return comment
    todo.pop("status", None)  # the task actor makes the operator's move from the request
    return f"{MOVE_REQUEST} {lane}. {comment.strip()}".strip()


def _edit_reply(task: str, todo: Mapping[str, Any], written: Written) -> Edited:
    taken(written)
    changed = ("notes" if field == _APPEND_NOTES else field for field in todo if field != _PLAN_REASON)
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
    read: TaskReader,
    edit: TaskEditor,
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
        raise refusal(400, {"error": 'a patch needs {"base": {...}, "changes": {...}} or a "comment"'})
    who = who_of(request)
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    lane = lane_id(str(changes["status"])) if "status" in changes else agent["state"]
    resume = _resumes(feed, agent, task, lane, who, entrypoint, started)
    reasoned = request.reason is not None
    if refused := _move_refused(feed, agent, task, lane, who, started=started, reasoned=reasoned, resume=resume):
        raise refused
    if reasoned and agent["state"] != lane:
        closing = f"{CLOSE_REASON} {request.reason}\n{REQUESTED_BY} {who.created_by}"
        comment = "\n".join(filter(None, (closing, comment.strip())))
    if holder_refusal(feed, agent, task, who) is not None and not comment.strip():
        comment = f"Edited by session {who.session}, not the holder: {', '.join(sorted(changes))}"
    write_steps.step("check")
    with EDIT_LOCK:
        write_steps.step("edit_lock")
        if (current := read(task)) is None:
            raise refusal(404, {"error": f"{task} has no record to read"})
        if (brief := changes.get("brief")) is not None:
            if "description" in changes:
                raise refusal(400, {"error": "an edit names a brief or a description, not both"})
            changes = _expanded_brief(changes, current)
        # `appendNotes` is no record field: it adds to the notes as they are now, so it has no base to go stale
        fields = {field: value for field, value in changes.items() if field not in (_APPEND_NOTES, _PLAN_REASON)}
        if refused := _field_refusal(task, fields, current, base):
            raise refused
        todo = _changed(
            fields,
            changes,
            current,
            brief=brief,
            attention=lane == feed.roles.attention,
            in_lane=agent["state"] == lane,
        )
        comment = _request_move(todo, comment, lane, who, moved=lane != agent["state"], resume=resume)
        if not todo and not comment.strip():
            return Edited(task=task, changed=[])
        write_steps.step("load")
        written = record_written(feed, task, who, lambda: edit(task, todo, comment, actor=who.actor))
    return _edit_reply(task, todo, written)


def _archived(request: TaskDeleteRequest, task: str, feed: BoardFeed, board: Board) -> Archived:
    """`_archive_one` once per `request_key`: an archive sent again under it writes nothing more."""
    reason, who = request.reason or "", who_of(request)
    return _REPLAYS.run(request.request_key, lambda: _archive_one(feed, board.archive, board.edit, task, reason, who))


def _archive_one(
    feed: BoardFeed, archive: TaskArchiver, edit: TaskEditor, task: str, reason: str, who: Who
) -> Archived:
    """Archive one `task` for `delete_task`."""
    if (agent := held_task(feed, task)) is None:
        if feed.is_archived(task):
            return Archived(task=task, requested=False)  # a retry of a write that applied
        raise not_held(feed, task)
    requested = who.actor == AGENT and agent["state"] != feed.roles.done
    if requested:
        written = record_written(
            feed, task, who, lambda: edit(task, {}, f"{ARCHIVE_REQUEST} {reason.strip()}".strip(), actor=who.actor)
        )
    else:
        written = record_written(feed, task, who, lambda: archive(task, reason, actor=who.actor))
    taken(written)
    return Archived(task=task, requested=requested)


def _completed(task: str, feed: BoardFeed, complete: TaskCompleter) -> Completed:
    if held_task(feed, task) is None:
        raise not_held(feed, task)
    taken(complete(task))
    return Completed(task=task)


def _unconfirmed(frozen: Mapping[str, Any], live: Live | None) -> bool:
    """Whether the harness no longer confirms the freezing session running: the task actor rechecks it before it lifts."""
    return bool(session := freezer_session(frozen)) and live is not None and not live(session)


def _freeze_requested(
    task: str,
    freeze: FrozenEdit | None,
    who: Who,
    feed: BoardFeed,
    edit: TaskEditor,
    started: Callable[[str], bool],
    live: Live | None,
) -> FreezeRequested:
    """Record a request that the task actor freeze `task`, or lift its freeze (`freeze` None): the actor alone writes
    `frozen`."""
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    freezing = freeze is not None
    first = f"{FREEZE_REQUEST} {freeze['reason']}" if freezing else UNFREEZE_REQUEST
    by = OPERATOR if who.actor == OPERATOR else who.created_by
    frozen = agent.get("frozen")
    if (
        not freezing
        and frozen
        and (why := unfreeze_refusal(task, frozen, by, started=started(task), gone=_unconfirmed(frozen, live)))
    ):
        raise refusal(409, {"error": why})
    comment = f"{first}\n{REQUESTED_BY} {by}"
    written = record_written(feed, task, who, lambda: edit(task, {}, comment, actor=who.actor))
    taken(written)
    return FreezeRequested(task=task, request="freeze" if freezing else "unfreeze")


def _restored(task: str, who: Who, feed: BoardFeed, restore: TaskRestorer) -> Restored:
    taken(record_written(feed, task, who, lambda: restore(task)))
    return Restored(task=task)


def _dispatched(
    task: str,
    request: TaskPatchRequest,
    feed: BoardFeed,
    dispatch: Dispatcher | None,
    started: bool,
    entrypoint: Entrypoint | None,
    live: Live | None,
) -> Dispatched:
    """The dispatch an `assignee` change names: it stands alone, and names the session to pin."""
    session = request.changes["assignee"]
    if set(request.changes) != {"assignee"} or not isinstance(session, str) or not session.strip():
        raise refusal(400, {"error": "a dispatch changes only `assignee`, to the session to pin"})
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
) -> Reopened:
    if landed(task):
        raise refusal(409, {"error": f"{task} has a merged pull request: its work shipped"})
    who = who._replace(actor=TASK_ACTOR) if who.actor == AGENT else who
    taken(record_written(feed, task, who, lambda: reopen(task, reason, actor=who.actor, ready=opened(task))))
    return Reopened(task=task)


def _retired(task: str, retire: TaskRetirer) -> Retired:
    taken(retire(task))
    return Retired(task=task)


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


def _searched(spec: CreateSpec, who: Who, details: dict[str, Any], duplicates: Duplicates | None) -> str | None:
    """The duplicate search of the create `spec` names: its record, which `details` then carries as `duplicate_search`;
    None when the create is no search's to judge. Raises the search's refusal.

    An agent's create names queries, or a `duplicateSearch` it was given, or a `source` the board holds one task for;
    one with none is refused, since the guard on its resolution has no candidates to hold it to.
    """
    queries = spec.duplicateQueries or []
    if not queries and not spec.source:
        if duplicates is not None and who.actor == AGENT and not spec.duplicateSearch:
            named = "a create names `duplicateQueries` (`--duplicate-search-queries` on `starpulse task create`)"
            raise refusal(409, {"error": f"{named}: words to search the board for a task that does this work"})
        return None
    if duplicates is None:
        if queries:
            raise refusal(409, {"error": "this server keeps no search index, so it cannot search for a duplicate"})
        return None
    text = "\n".join([spec.title, details["description"], *details.get("references", [])])
    try:
        return duplicate_search(duplicates, queries, text, source=spec.source or "")
    except Linked as linked:
        why = f"LINKED {linked}; not filing a second task for the work an open task carries"
        raise refusal(409, {"error": why}) from linked
    except EmbeddingError as exc:
        raise refusal(409, {"error": f"the duplicate search failed: {type(exc).__name__}: {exc}"}) from exc


class _Into(NamedTuple):
    """What a create files into, and what its `claim` is held to and published through."""

    create: TaskCreator
    feed: BoardFeed | None
    duplicates: Duplicates | None
    board: Board | None
    dispatch: Dispatcher | None
    entrypoint: Entrypoint | None
    live: Live | None


def _claim_refusal(session: str, status: str | None, into: _Into) -> Refusal | None:
    """Why `session` may not file a task as held by it, asked before the create so a refused one leaves no task."""
    if into.feed is None or into.dispatch is None:
        return refusal(501, {"error": "this deployment publishes no dispatch events, so a create takes no claim"})
    roles = into.feed.roles
    if roles.ready is None or (status and lane_id(status) not in (roles.ready, roles.attention, roles.working)):
        only = "a claim takes a task filed Ready, Needs attention or In Progress, on a board with a Ready lane"
        return refusal(409, {"error": only})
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
    write_steps.step("check")
    searched = _searched(spec, who, details, into.duplicates)
    write_steps.step("search")
    if searched:
        details["duplicateSearch"] = searched
    if "dependencies" in details:
        dependencies = [
            siblings.get(item[len(_REF) :], item) if item.startswith(_REF) else item for item in details["dependencies"]
        ]
        if unresolved := [item for item in dependencies if item.startswith(_REF)]:
            missing = ", ".join(unresolved)
            raise refusal(409, {"error": f"depends on {missing}, which no earlier task in the batch created"})
        details["dependencies"] = dependencies
    if spec.blocks:
        if feed is None or board is None:
            why = "this board takes no blocks: it has no feed to check the blocked tasks against"
            raise refusal(409, {"error": why})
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
        migration = "".join(f" ({detail})" for detail in error.detail)  # `lock_holders` names a migrate holding it
        raise refusal(503, {"error": f"the database is locked{migration}; send the create again"}) from error
    if not written.ok:
        raise refusal(
            409,
            {"error": written.output, "skill": written.skill, **({"duplicateSearch": searched} if searched else {})},
        )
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
            why = f"a session claims one task: an earlier op of this batch claimed one for {op.session}"
            raise refusal(409, {"error": why})
        made = _REPLAYS.run(op.request_key, lambda: _create(op, into, siblings, cohort=cohort))
        if op.ref:
            siblings[op.ref] = made.task
        if op.claim and made.unheld is None:
            claimed.add(str(op.session))
        return made

    return TasksBatched(results=batched(ops, applied))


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
    into = _Into(create, feed, duplicates, board, dispatch, entrypoint, live)
    return _REPLAYS.run(request.request_key, lambda: _create(request, into, {}))


class Onto(NamedTuple):
    """What a patch or an archive writes to, and what it is judged against."""

    feed: BoardFeed
    board: Board
    landed: Callable[[str], bool]
    started: Callable[[str], bool]
    opened: Callable[[str], bool]
    dispatch: Dispatcher | None
    entrypoint: Entrypoint | None
    live: Live | None


def _reopens(request: TaskPatchRequest, feed: BoardFeed) -> bool:
    """Whether the patch reopens: a `status` back to work with its `reason`, which otherwise goes only with Done. The
    board refuses a task that is not Done."""
    status = request.changes.get("status")
    back = (feed.roles.working, feed.roles.ready)
    return request.reason is not None and status is not None and lane_id(status) in back


def _patch(request: TaskPatchRequest, task: str, onto: Onto) -> BaseModel:
    """`_patched` once per `request_key`: an edit sent again under it answers the first send's body."""
    return _REPLAYS.run(request.request_key, lambda: _patched(request, task, onto))


def _patched(request: TaskPatchRequest, task: str, onto: Onto) -> BaseModel:
    """Do what the fields `request` changes say: `TaskPatchRequest` lists each."""
    feed, board, changes = onto.feed, onto.board, request.changes
    who, comment = who_of(request), request.comment or ""
    if "frozen" in changes:
        return _freeze_requested(task, changes["frozen"], who, feed, board.edit, onto.started, onto.live)
    if "completed" in changes:
        return _completed(task, feed, board.complete)
    if "retired" in changes:
        return _retired(task, board.retire)
    if _reopens(request, feed):
        if comment or changes.keys() - {"status", "archived"}:
            raise refusal(400, {"error": "a reopen changes only `status`, and `archived` when it was archived"})
        return _reopened(task, str(request.reason), who, feed, board.reopen, onto.landed, onto.opened)
    if "archived" in changes:
        if "status" in changes:
            lanes = f"{feed.roles.working} or {feed.roles.ready}"
            raise refusal(409, {"error": f"only a Done task reopens, into {lanes}: {task} does not"})
        return _restored(task, who, feed, board.restore)
    if "assignee" in changes:
        return _dispatched(task, request, feed, onto.dispatch, onto.started(task), onto.entrypoint, onto.live)
    ((field, value), *others) = list(changes.items()) or [("", None)]
    if not others and field in _WAITS and field not in request.base:
        return park_task(task, _WAITS[field], value, comment, who, feed, board.read, board.edit)
    return _edited(request, task, feed, board.read, board.edit, started=onto.started, entrypoint=onto.entrypoint)


@with_request(
    TaskBatchRequest,
    "Writing tasks",
    context=lambda onto, create, duplicates=None, **__: {"keys": getattr(onto.board, "keys", None)},
)
def write_tasks(
    request: TaskBatchRequest,
    onto: Onto,
    create: TaskCreator,
    duplicates: Duplicates | None = None,
) -> TasksBatched:
    """Run each op of `request.ops` as its own route does: one result per op, in order, that route's body or
    the `error` that refused it. One refusal leaves the others written.

    A board set to `cohort_milestone` refuses each create with no `milestone` in a batch of two or more; a create naming
    a `ref:<label>` dependency on an earlier create's `ref` gets that one's new id, and is refused when that one was. A
    session claims one task of a batch.
    """
    into = _Into(create, onto.feed, duplicates, onto.board, onto.dispatch, onto.entrypoint, onto.live)
    return _BATCHES.run(request.request_key, lambda: _batched(request.ops, into, onto))


@with_request(
    TaskPatchRequest, "Writing a task", context=lambda task, onto: {"keys": getattr(onto.board, "keys", None)}
)
def patch_task(request: TaskPatchRequest, task: str, onto: Onto) -> BaseModel:
    """Change `task` as `PATCH /api/tasks/{id}` says: the body of what the changed fields do."""
    return _patch(request, task, onto)


@with_request(TaskDeleteRequest, "Archiving a task")
def delete_task(request: TaskDeleteRequest, task: str, feed: BoardFeed, board: Board) -> Archived:
    """Archive `task` as `DELETE /api/tasks/{id}` says."""
    return _archived(request, task, feed, board)
