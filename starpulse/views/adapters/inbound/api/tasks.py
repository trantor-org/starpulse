"""What the task routes of `/api/v1` and the page's stream read a task with: what a task's open draws beside its record,
and the seams its writes are made on."""

import re
from collections.abc import Callable, Collection, Mapping
from typing import TYPE_CHECKING, Any

from pydantic_core import from_json
from starlette.requests import Request

from starpulse.contracts.api.dto.errors import (
    ChangesUnavailable,
    NotHere,
    Unimplemented,
    relayed,
)
from starpulse.contracts.api.dto.pages import TaskMoves
from starpulse.contracts.api.dto.task.record import TaskRecordDoc, TaskRecordMilestone
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.sessions.dispatched import started as started_by
from starpulse.event_log.store.actor_history import ActorHistory
from starpulse.views.adapters.inbound.api.answering import answers, seams
from starpulse.views.application.commands.machines import known_machines
from starpulse.views.application.commands.policies import accepted_machines
from starpulse.views.application.commands.tasks import Onto
from starpulse.views.application.queries.machine_rows import trail_rows
from starpulse.views.application.queries.responses import task_spend_body
from starpulse.views.application.queries.task.detail import move_rows
from starpulse.views.model.machine_shape import Documents

if TYPE_CHECKING:  # annotation only
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.views.adapters.inbound.api.routing import Api
    from starpulse.views.ports.services import Services


#: The page's rule for the doc an entry names, so every Docs row it can draw is one the record lists.
_PAGE_DOC_ID = re.compile(r"doc-\d+\b")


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
    with seams(request).feed.one_answer():  # the task's row is read once, on one connection
        api, key = _held(request)
        return TaskMoves.model_validate({"items": move_rows(api.feed.moves_of(key))})


def spend_of(api: Api, name: str) -> bytes | None:
    """The spend reply's body for the task a key, UUID or alias names, None for none; raises 501 with no harness
    telemetry."""
    with api.feed.one_answer():  # the task's row is read once
        key, lane = api.feed.lane_of(name)
        if lane is None:
            return None
        body, status = task_spend_body(api.services.telemetry, key, api.clock(), api.feed.cell_fields(key))
    if status == 501:  # this server receives no harness telemetry
        raise Unimplemented(error="this server collects no harness telemetry").refused()
    if status != 200:
        raise relayed(status, from_json(body)["error"])  # the body's own code is the causeless one
    return body


def beside_task(api: Api, key: str, milestone: Mapping[str, Any] | None, documentation: list[str]) -> dict[str, Any]:
    """What a task's record holds beside the task keyed `key`, whose `milestone` record and `documentation` are these;
    a member its own read would refuse is empty."""
    held = TaskRecordMilestone(**milestone) if milestone else None
    return {
        "rows": trail_rows(key, api.feed),
        "moves": move_rows(api.feed.moves_of(key)),
        "milestone": held,
        "docs": _docs(api, [*(held.specs if held else []), *documentation]),
        "faults": ActorHistory(api.history.engine).actor_faults(key),
    }


def _docs(api: Api, entries: list[str]) -> list[TaskRecordDoc]:
    """The docs `entries` name, a bare id, a `doc-N — path` bullet or a file whose name opens with its id."""
    named = (_PAGE_DOC_ID.match(entry) or _PAGE_DOC_ID.match(entry.rsplit("/", 1)[-1]) for entry in entries)
    if not (ids := list(dict.fromkeys(found.group() for found in named if found))):
        return []
    return [
        TaskRecordDoc.model_validate({"key": doc["id"], "title": doc["title"], "type": doc["type"]})
        for doc in api.board.doc_titles(ids)
    ]


def accepted_of(services: Services) -> Callable[..., Documents]:
    """The machines a write's `event` proof may name; given their `names`, only those are read from the store."""

    def accepted(names: Collection[str] | None = None) -> Documents:
        return accepted_machines(
            known_machines(services.documents, services.machines, names), services.shipped_machines
        )

    return accepted


def onto_of(api: Api) -> Onto:
    """What the task writes of `api` are made on and judged against."""
    services = api.services

    def started(task: str) -> bool:
        return started_by(api.history.engine, task)

    return Onto(
        api.feed,
        api.board,
        started,
        services.dispatch,
        services.entrypoint,
        services.live,
        services.tell_holder,
        accepted_of(services),
        services.running,
    )
