"""The `/api/v1` task writes, each answering the Task's `BASIC` view and its status, once per `requestId`. The status is 202 while the task actor still has to act, on any task of a batch. A batch lands
whole or not at all.

DELETE and `:undelete` archive and restore as an edit of `archived` does; having no body, they take their writer from
the `X-StarPulse-Writer` header."""

from collections.abc import Callable, Sequence
from contextlib import nullcontext
from functools import cache
from typing import Any, NamedTuple

from pydantic_core import to_json

from starpulse.board import NativeBoard
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.writes import AGENT, ANONYMOUS, OPERATOR, Unmade, answering, handing
from starpulse.contracts.api.dto.errors import Refusal, SkillConflict, Unprocessable
from starpulse.contracts.api.dto.requests import TaskPatchRequest
from starpulse.contracts.api.dto.results import Created, Parked
from starpulse.contracts.api.dto.v1.tasks import (
    BatchCreateRequestV1,
    BatchPatchV1,
    BatchUpdateRequestV1,
    CreateRequestV1,
    TaskPatchRequestV1,
)
from starpulse.contracts.requests.writer import CLOUD
from starpulse.machine_engine.model.state_roles import ATTENTION, WAITING
from starpulse.views.application.commands.guard import (
    checked,
    current_etag,
    held_state,
    naming,
    with_request,
)
from starpulse.views.application.commands.replays import Replays
from starpulse.views.application.commands.tasks import (
    WAITS,
    Into,
    Onto,
    apply_edit,
    batch_of,
    comparing,
    create_all,
    create_one,
    writer_refusal,
)
from starpulse.views.application.commands.validation import profile_judge

_CREATES = Replays()
_EDITS = Replays()
_BATCH_CREATES = Replays()
_BATCH_EDITS = Replays()
#: What each write did, kept apart from its answer: a view that cannot be read drops the answer alone, so the repeat
#: reads it again without writing again.
_CREATE_WRITES = Replays()
_EDIT_WRITES = Replays()
_BATCH_CREATE_WRITES = Replays()
_BATCH_EDIT_WRITES = Replays()
_ITEM_EDIT_WRITES = Replays()  # one item of a batch update, under its own `requestId`

#: The `BASIC` view of the Task keyed, as its JSON bytes.
View = Callable[[str], bytes]
#: `View` of each of the tasks keyed, in their order, all read together.
Views = Callable[[Sequence[str]], list[bytes]]


class Answer(NamedTuple):
    status: int
    body: bytes


def _beside(card: bytes, fields: dict[str, object]) -> bytes:
    """`card`, a JSON object's bytes, with `fields` added."""
    return card[:-1] + b"," + to_json(fields)[1:] if fields else card


def _listed(cards: Sequence[bytes]) -> bytes:
    return b'{"tasks":[' + b",".join(cards) + b"]}"


def _left(made: Created) -> dict[str, object]:
    """What a create asked for beside its task that could not be done."""
    return made.model_dump(exclude={"task"}, exclude_none=True)


def _unstale(request: TaskPatchRequest, task: str, onto: Onto) -> None:
    """Raise the 409 for an edit whose `etag` is no longer `task`'s."""
    if request.etag is not None:
        current_etag(task, request.etag, onto.feed.etag(task))


def _read_by(board: NativeBoard, feed: BoardFeed, task: str | None = None) -> dict[str, Any]:
    """The validation context a task write is read in: the board's task `keys`, how it spells its own values, each
    looked up once however many of a batch's tasks hold it, and the judge of its validation profile over `task`, the
    one an edit writes."""
    spell = getattr(board, "spell", None)
    return {
        "keys": getattr(board, "keys", None),
        "spell": spell and cache(spell),
        "profile": profile_judge(feed.engine, lambda named: board.read(feed.locate(named)[0])),  # an alias too
        "task": task,
    }


def _pinned(request: CreateRequestV1, made: Created) -> bool:
    """Whether the task actor still has to pin the claim `request` made."""
    return bool(request.claim) and made.unheld is None


@with_request(CreateRequestV1, "Creating a task", context=lambda into, view: _read_by(into.board, into.feed))
def create_task_v1(request: CreateRequestV1, into: Into, view: View) -> Answer:
    """Create the task `request` names, as `create_task` does; a claim answers 202, the task actor pinning it."""

    def created() -> Answer:
        made = _CREATE_WRITES.run(request.requestId, lambda: create_one(request, into))
        return Answer(202 if _pinned(request, made) else 201, _beside(view(made.task), _left(made)))

    return _CREATES.run(request.requestId, created)


@with_request(BatchCreateRequestV1, "Creating tasks", context=lambda into, views: _read_by(into.board, into.feed))
def batch_create_v1(request: BatchCreateRequestV1, into: Into, views: Views) -> Answer:
    """Create the tasks `request.requests` name, in order, all of them or none (`create_all`)."""

    def written() -> list[Created]:
        return create_all([spec.model_copy(update={"request_key": spec.requestId}) for spec in request.requests], into)

    def created() -> Answer:
        made = _BATCH_CREATE_WRITES.run(request.requestId, written)
        status = 202 if any(map(_pinned, request.requests, made, strict=True)) else 201
        cards = views([one.task for one in made])
        return Answer(status, _listed([_beside(card, _left(one)) for card, one in zip(cards, made, strict=True)]))

    return _BATCH_CREATES.run(request.requestId, created)


def _edit_one(request: TaskPatchRequest, task: str, onto: Onto) -> tuple[bool, list[str]]:
    """Edit `task` as `request` says, over its `etag`: whether the task actor still has to act, and the lane rules the
    edit broke."""
    # only a change to a wait parks, so no other edit reads the task ahead of its write
    before = held_state(onto.feed, task) if request.changes.keys() & WAITS.keys() else None
    # held to the write: two edits over one etag land once
    with handing() as asked, nullcontext() if request.etag is None else onto.feed.recording_of(task), comparing():
        if not request.changes:  # the writer compares the etag of an edit, and a comment alone is none
            _unstale(request, task, onto)
        made = apply_edit(request, task, onto)
    # a park on a Waiting task is the wait itself; the task actor moves every other parked one
    parked = isinstance(made, Parked) and before not in (None, onto.feed.roles.meant(WAITING))
    return bool(asked) or parked, getattr(made, "warnings", None) or []


@with_request(
    TaskPatchRequestV1,
    "Writing a task",
    context=lambda task, onto, view: _read_by(onto.board, onto.feed, task),
)
def edit_task_v1(request: TaskPatchRequestV1, task: str, onto: Onto, view: View) -> Answer:
    """Change `task` as `patch_task` does, its `etag` compared where a `base` is there."""

    def written() -> tuple[int, dict[str, object]]:
        pending, warnings = _edit_one(request, task, onto)
        return 202 if pending else 200, {"warnings": warnings} if warnings else {}

    def edited() -> Answer:
        with answering(onto.feed.roles.meant(ATTENTION) or "") as cards:
            status, beside = _EDIT_WRITES.run(request.requestId, written)
        # no card: no writer serves this process, or an earlier send made the write
        card = onto.feed.answered_task(cards[-1]) if cards else view(task)
        return Answer(status, _beside(card, beside))

    return _EDITS.run(request.requestId, edited)


def _unmade(unmade: Unmade, task: str, onto: Onto) -> Refusal:
    """The refusal of the write of `task` the store's writer refused."""
    if unmade.refused is not None:
        return writer_refusal(onto.feed, task, unmade.refused)
    why = unmade.invalid or {}
    error = f"{task}: {why.get('error', '')}"
    return SkillConflict(error=error, skill=why.get("skill", ""), rule=why.get("rule", "")).refused()


def _each_once(tasks: Sequence[str]) -> None:
    """Raise for a batch that writes a task twice: each edit is composed from what is committed, so the second would not
    hold the first."""
    for at, task in enumerate(tasks):
        if (first := tasks.index(task)) != at:
            with naming(at):
                raise Unprocessable(error=f"{task} is already written by requests[{first}]").refused()


def _edit_all(edits: Sequence[BatchPatchV1], onto: Onto) -> tuple[int, list[tuple[str, dict[str, object]]]]:
    """Make each of `edits` as `edit_task_v1` makes one, all of them as one write: the batch's status, and for each in
    order its task and what its answer says beside the record. A refused one is raised, naming its position, and none
    lands."""
    located = onto.feed.locate_many([edit.task for edit in edits])
    tasks = [located[edit.task][0] for edit in edits]
    _each_once(tasks)
    with _ITEM_EDIT_WRITES.holding(edit.requestId for edit in edits if edit.requestId) as kept:
        # an item answered before is neither written again nor judged against the etag its own write moved
        made = {at: kept[edit.requestId] for at, edit in enumerate(edits) if edit.requestId in kept}
        with batch_of(tasks, onto) as held:
            try:
                with onto.board.together() as batch:
                    for at, (edit, task) in enumerate(zip(edits, tasks, strict=True)):
                        if at not in made:
                            with naming(at), batch.composing(at):
                                keyed = edit.model_copy(update={"request_key": edit.requestId})
                                made[at] = _edit_one(keyed, task, held)
            except Unmade as unmade:
                with naming(unmade.request):
                    raise _unmade(unmade, tasks[unmade.request], onto) from unmade
        onto.feed.lanes_committed()
        for at, edit in enumerate(edits):
            pending, own = made[at]
            made[at] = pending, list(dict.fromkeys([*own, *batch.warnings.get(at, [])]))
            if edit.requestId:
                kept[edit.requestId] = made[at]
    beside: list[dict[str, object]] = [{"warnings": made[at][1]} if made[at][1] else {} for at in range(len(edits))]
    return 202 if any(pending for pending, _ in made.values()) else 200, list(zip(tasks, beside, strict=True))


@with_request(BatchUpdateRequestV1, "Writing tasks", context=lambda onto, views: _read_by(onto.board, onto.feed))
def batch_update_v1(request: BatchUpdateRequestV1, onto: Onto, views: Views) -> Answer:
    """Change the tasks `request.requests` name, in order, all of them or none (`_edit_all`)."""

    def edited() -> Answer:
        status, made = _BATCH_EDIT_WRITES.run(request.requestId, lambda: _edit_all(request.requests, onto))
        cards = views([task for task, _ in made])
        return Answer(status, _listed([_beside(card, beside) for card, (_, beside) in zip(cards, made, strict=True)]))

    return _BATCH_EDITS.run(request.requestId, edited)


def named_by(writer: str) -> dict[str, str]:
    """What a patch's body names for the writer `writer`: `operator`, `agent` or `<harness>:<session>`. Nothing for "",
    which no HTTP request sends."""
    if writer in ("", OPERATOR, AGENT):  # `agent` is an agent with no session to name
        return {"actor": writer} if writer else {}
    if writer == CLOUD:  # it names no session, so its harness alone is the writer
        return {"harness": CLOUD}
    harness, _, session = writer.rpartition(":")
    return {"session": session} | ({"harness": harness} if harness else {})


def actor_of(writer: str) -> str:
    """The actor the header's `writer` is: the operator, an agent for a session, or anonymous for none."""
    return named_by(writer).get("actor") or (AGENT if writer else ANONYMOUS)


def move_task_v1(writer: str, task: str, onto: Onto, **sent: Any) -> tuple[bool, list[str]]:
    """Write `sent` to `task` as the header's `writer`, every rule judging it as it judges an edit, a move of `status` or
    `move_to` included, which no route's edit takes: whether the task actor still has to act, and the lane rules the
    write broke."""
    body = named_by(writer) | sent
    read = _read_by(onto.board, onto.feed, task)
    request = checked(TaskPatchRequest, lambda: TaskPatchRequest.model_validate(body, context=read))
    return _edit_one(request, task, onto)


def _archived_edit(writer: dict[str, str], task: str, onto: Onto, **sent: Any) -> Any:
    body = writer | sent
    return apply_edit(checked(TaskPatchRequest, lambda: TaskPatchRequest.model_validate(body)), task, onto)


def archive_task_v1(writer: str, reason: str | None, task: str, onto: Onto) -> int:
    """Archive `task`, and answer the status: an agent's archive only asks the task actor, a 202; a Done task is
    refused."""
    archived = _archived_edit(named_by(writer), task, onto, changes={"archived": True}, reason=reason)
    return 202 if archived.requested else 200


def restore_task_v1(writer: str, task: str, onto: Onto) -> None:
    """Return the archived `task` to the board."""
    _archived_edit(named_by(writer), task, onto, changes={"archived": False})
