"""The `/api/v1` task writes: the writes of the unversioned routes, each answering the Task's `BASIC` view and its status,
once per `requestId`. The status is 202 while the task actor still has to act."""

from collections.abc import Callable
from typing import NamedTuple

from pydantic_core import to_json

from starpulse.board.model.writes import handing
from starpulse.contracts.api.dto.errors import StaleEdit
from starpulse.contracts.api.dto.results import Parked
from starpulse.contracts.api.dto.v1_tasks import CreateRequestV1, TaskPatchRequestV1
from starpulse.views.application.commands.guard import EDIT_LOCK, held_task, with_request
from starpulse.views.application.commands.replays import Replays
from starpulse.views.application.commands.tasks import Into, Onto, apply_edit, create_one

_CREATES = Replays()
_EDITS = Replays()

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
        made = create_one(request, into)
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

    def edited() -> Answer:
        before = held_task(onto.feed, task, lean=True)
        with handing() as asked, EDIT_LOCK:  # held to the write: two edits over one etag land once
            if request.etag is not None and request.etag != onto.feed.etag(task):
                raise StaleEdit(ident=task, stale=["etag"], current={}).refused()
            made = apply_edit(request, task, onto)
        # a park on a Waiting task is the wait itself; the task actor moves every other parked one
        parked = isinstance(made, Parked) and before is not None and before["state"] != onto.feed.roles.waiting
        warnings = getattr(made, "warnings", None)
        return Answer(202 if asked or parked else 200, _beside(view(task), {"warnings": warnings} if warnings else {}))

    return _EDITS.run(request.requestId, edited)
