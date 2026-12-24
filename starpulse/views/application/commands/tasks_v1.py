"""The `/api/v1` task writes: the writes of the unversioned routes, each answering the Task's `BASIC` view and its status,
once per `requestId`. The status is 202 while the task actor still has to act.

DELETE and `:undelete` archive and restore as an edit of `archived` does; having no body, they take their writer from
the `X-StarPulse-Writer` header."""

from collections.abc import Callable
from typing import Any, NamedTuple

from pydantic_core import to_json

from starpulse.board.model.writes import OPERATOR, handing
from starpulse.contracts.api.dto.errors import StaleEdit
from starpulse.contracts.api.dto.requests import TaskPatchRequest
from starpulse.contracts.api.dto.results import Parked
from starpulse.contracts.api.dto.v1_tasks import CreateRequestV1, TaskPatchRequestV1
from starpulse.views.application.commands.guard import EDIT_LOCK, checked, held_task, with_request
from starpulse.views.application.commands.replays import Replays
from starpulse.views.application.commands.tasks import Into, Onto, apply_edit, create_one

_CREATES = Replays()
_EDITS = Replays()
#: What each write did, kept apart from its answer: a view that cannot be read drops the answer alone, so the repeat
#: reads it again without writing again.
_CREATE_WRITES = Replays()
_EDIT_WRITES = Replays()

#: The `BASIC` view of the Task keyed, as its JSON bytes.
View = Callable[[str], bytes]


class Answer(NamedTuple):
    status: int
    body: bytes


def _beside(card: bytes, fields: dict[str, object]) -> bytes:
    """`card`, a JSON object's bytes, with `fields` added."""
    return card[:-1] + b"," + to_json(fields)[1:] if fields else card


@with_request(
    CreateRequestV1, "Creating a task", context=lambda into, view: {"keys": getattr(into.board, "keys", None)}
)
def create_task_v1(request: CreateRequestV1, into: Into, view: View) -> Answer:
    """Create the task `request` names, as `create_task` does; a claim answers 202, the task actor pinning it."""

    def created() -> Answer:
        made = _CREATE_WRITES.run(request.requestId, lambda: create_one(request, into))
        left = made.model_dump(exclude={"task"}, exclude_none=True)
        return Answer(202 if request.claim and made.unheld is None else 201, _beside(view(made.task), left))

    return _CREATES.run(request.requestId, created)


@with_request(
    TaskPatchRequestV1,
    "Writing a task",
    context=lambda task, onto, view: {"keys": getattr(onto.board, "keys", None)},
)
def edit_task_v1(request: TaskPatchRequestV1, task: str, onto: Onto, view: View) -> Answer:
    """Change `task` as `patch_task` does, its `etag` compared where a `base` is there."""

    def written() -> tuple[int, dict[str, object]]:
        before = held_task(onto.feed, task, lean=True)
        with handing() as asked, EDIT_LOCK:  # held to the write: two edits over one etag land once
            if request.etag is not None and request.etag != onto.feed.etag(task):
                raise StaleEdit(ident=task, stale=["etag"], current={}).refused()
            made = apply_edit(request, task, onto)
        # a park on a Waiting task is the wait itself; the task actor moves every other parked one
        parked = isinstance(made, Parked) and before is not None and before["state"] != onto.feed.roles.waiting
        warnings = getattr(made, "warnings", None)
        return 202 if asked or parked else 200, {"warnings": warnings} if warnings else {}

    def edited() -> Answer:
        status, beside = _EDIT_WRITES.run(request.requestId, written)
        return Answer(status, _beside(view(task), beside))

    return _EDITS.run(request.requestId, edited)


def _named(writer: str) -> dict[str, str]:
    """What a patch's body names for the writer `writer`, the header's `operator` or `<harness>:<session>`: nothing for
    none, which the patch records anonymous."""
    if writer in ("", OPERATOR):
        return {"actor": writer} if writer else {}
    harness, _, session = writer.rpartition(":")
    return {"session": session} | ({"harness": harness} if harness else {})


def _archived_edit(writer: str, task: str, onto: Onto, **sent: Any) -> Any:
    body = _named(writer) | sent
    return apply_edit(checked(TaskPatchRequest, lambda: TaskPatchRequest.model_validate(body)), task, onto)


def archive_task_v1(writer: str, reason: str | None, task: str, onto: Onto, view: View) -> Answer:
    """Archive `task`: an agent's archive of one not Done only asks the task actor, and answers 202."""
    archived = _archived_edit(writer, task, onto, changes={"archived": True}, reason=reason)
    return Answer(202 if archived.requested else 200, view(task))


def restore_task_v1(writer: str, task: str, onto: Onto, view: View) -> Answer:
    """Return the archived `task` to the board."""
    _archived_edit(writer, task, onto, changes={"archived": False})
    return Answer(200, view(task))
