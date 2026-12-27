"""What the task routes of `/api/v1` and the page's stream read a task with: its record as the board stores it, what a
task's open draws beside it, and the seams its writes are made on."""

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic_core import from_json
from starlette.requests import Request

from starpulse.board.adapters.holder_idle import started as started_by
from starpulse.contracts.api.dto.errors import (
    ChangesUnavailable,
    NotHere,
    Refusal,
    Unimplemented,
    relayed,
)
from starpulse.contracts.api.dto.pages import TaskMoves
from starpulse.contracts.api.dto.task_record import TaskRecordDoc, TaskRecordMilestone
from starpulse.event_log.store.action_runs import ActionRuns
from starpulse.event_log.stream import Unavailable
from starpulse.views.adapters.inbound.api.answering import answers, seams
from starpulse.views.application.commands.machines import known_machines
from starpulse.views.application.commands.policies import accepted_machines
from starpulse.views.application.commands.tasks import Onto, task_record
from starpulse.views.application.queries.machine_rows import trail_rows
from starpulse.views.application.queries.responses import cited_pulls, spend_response
from starpulse.views.application.queries.task_detail import move_rows
from starpulse.views.model.machine_shape import Documents

if TYPE_CHECKING:  # annotation only
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.views.adapters.inbound.api.routing import Api
    from starpulse.views.ports.services import Services


#: The page's rule for the doc an entry names, so every Docs row it can draw is one the record lists.
_PAGE_DOC_ID = re.compile(r"doc-\d+\b")


def board_record(api: Api, name: str) -> tuple[int, dict[str, Any]]:
    """The task `name` as the board stores it, as a status and body."""
    with api.feed.pinned_rows():
        try:
            answer = 200, task_record(api.feed, api.board.read, name, api.board.read_archived)
        except Refusal as refused:  # a read answers a refusal as its status and body
            answer = refused.status, refused.model.model_dump(by_alias=True, exclude_unset=True)
    return answer


def stored_record(api: Api, name: str) -> tuple[int, dict[str, Any]]:
    """`board_record` with the pull requests the task's links name attached."""
    with api.feed.pinned_rows():
        answer = board_record(api, name)
        links = api.feed.cited(name) if answer[0] == 200 else []
    if pulls := cited_pulls(api.feed.changes, api.services.pulls, links):
        answer[1]["record"]["pulls"] = pulls
    return answer


def stream_position(api: Api) -> int:
    """The stream position a read is taken at; 503 while the Board's changes are unavailable."""
    try:
        return api.snapshots.position()
    except Unavailable as exc:
        raise ChangesUnavailable().refused() from exc


def history_key(task: str, feed: BoardFeed) -> str:
    """The key `task`'s history is filed under."""
    return feed.keys.canonical(task) if feed.keys else task


def made_by(api: Api, task: str) -> dict | None:
    """Who made the Board task `task` and when, as its history holds it."""
    return api.history.creation(history_key(task, api.feed))


def _held(request: Request) -> tuple[Api, str]:
    """The request's seams and the key of the task its path names, an archived one too; 404 for none."""
    api = seams(request)
    name = request.path_params["id"]
    key, lane = api.feed.lane_of(name)
    if lane is None:
        raise NotHere(noun="task", ref=name).refused()
    return api, key


@answers("task_moves")
def moves(request: Request) -> TaskMoves:
    with seams(request).feed.pinned_rows():  # the task's row is read once, on one connection
        api, key = _held(request)
        return TaskMoves.model_validate({"items": move_rows(api.feed.moves_of(key))})


def held_spend(request: Request) -> list[dict[str, Any]]:
    """The spend by phase of the task the request's path names; 404 for none, 501 with no harness telemetry."""
    with seams(request).feed.pinned_rows():  # the task's row is read once
        api, key = _held(request)
        if (phases := _spend(api, key)) is None:
            raise Unimplemented(error="this server collects no harness telemetry").refused()
        return phases


def beside_task(api: Api, key: str, milestone: str | None, documentation: list[str]) -> dict[str, Any]:
    """What a task's record holds beside the task keyed `key`, which names `milestone` (a key or UUID) and
    `documentation`; a member its own read would refuse is empty."""
    held = _milestone(api, milestone)
    body, status = spend_response(api.services.telemetry, key, api.clock(), {key: api.feed.cell_fields(key)})
    return {
        "rows": trail_rows(key, api.feed),
        "moves": move_rows(api.feed.moves_of(key)),
        "spend": from_json(body)["spend"] if status == 200 else None,
        "milestone": held,
        "docs": _docs(api, [*(held.specs if held else []), *documentation]),
        "faults": ActionRuns(api.history.engine).actor_faults(key),
    }


def _milestone(api: Api, name: str | None) -> TaskRecordMilestone | None:
    if not name:
        return None
    if (found := api.board.read_milestone(name)) is None:
        return None
    return TaskRecordMilestone(title=found["title"], description=found["description"], specs=found["specs"])


def _docs(api: Api, entries: list[str]) -> list[TaskRecordDoc]:
    """The docs `entries` name, a bare id, a `doc-N — path` bullet or a file whose name opens with its id."""
    named = (_PAGE_DOC_ID.match(entry) or _PAGE_DOC_ID.match(entry.rsplit("/", 1)[-1]) for entry in entries)
    if not (ids := list(dict.fromkeys(found.group() for found in named if found))):
        return []
    found = (record for record in api.board.read_docs(ids) if record)
    return [TaskRecordDoc(key=doc["id"], title=doc["title"], type=doc["type"]) for doc in found]


def _spend(api: Api, task: str) -> list[dict[str, Any]] | None:
    body, status = spend_response(api.services.telemetry, task, api.clock(), {task: api.feed.cell_fields(task)})
    if status == 501:  # this server receives no harness telemetry
        return None
    if status != 200:
        raise relayed(status, from_json(body)["error"])  # the body's own code is the causeless one
    return from_json(body)["spend"]


def accepted_of(services: Services) -> Callable[[], Documents]:
    """The machines a write's `event` proof may name."""
    return lambda: accepted_machines(known_machines(services.documents, services.machines), services.forge_machines)


def onto_of(api: Api) -> Onto:
    """What the task writes of `api` are made on and judged against."""
    services = api.services

    def cited(task: str) -> list[dict[str, Any]]:
        return stored_record(api, task)[1].get("record", {}).get("pulls", [])

    def landed(task: str) -> bool:
        return any(pull.get("merged") or pull.get("state") == "MERGED" for pull in cited(task))

    def opened(task: str) -> bool:
        return any(pull.get("state") == "OPEN" for pull in cited(task))

    def started(task: str) -> bool:
        return started_by(api.history.engine, task)

    return Onto(
        api.feed,
        api.board,
        landed,
        started,
        opened,
        services.dispatch,
        services.entrypoint,
        services.live,
        services.tell_holder,
        accepted_of(services),
    )
