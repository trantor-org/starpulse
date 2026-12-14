"""`GET /api/views/{key}/model`: the View model of a built-in View, grouped by the Shaper its Template names."""

from collections.abc import Callable
from typing import Any

from pydantic_core import from_json, to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.feed.summaries import Worked
from starpulse.contracts.api.dto.errors import refusal
from starpulse.contracts.api.dto.requests import TaskListRequest
from starpulse.views.application.queries.task_list import selection_of
from starpulse.views.model.encoding import milestone_done, recent_settled
from starpulse.views.model.machine_shape import drawn
from starpulse.views.model.shapers import SHAPERS

#: The built-in Views by key, each with the Template that draws it and the Shaper that Template names.
BUILT_IN = {"kanban": ("kanban", "group-by-state")}
#: The machines whose rows a Card's status line reads, and the newest trail steps each row carries.
_ROW_MACHINES = ("harness", "ci")
_TRAIL = 5
_ROW = (
    *((name, name, None) for name in ("machine", "id", "title", "model", "task", "state", "steps", "active")),
    ("trail", "trail", tuple((name, name, None) for name in ("state", "event", "at", "id"))),
)
#: More Tasks than a Board holds: a view draws every Task the list keeps.
_EVERY = 1_000_000
#: The Summary's fields no Card draws.
_UNDRAWN = frozenset({"uuid", "key", "updatedAt", "finishedDependencies", "profile", "kind"})


def view_model(
    key: str, feed: BoardFeed, worked: Worked, now: float, prefix: str, position: Callable[[], int]
) -> bytes:
    """The View model of the built-in View `key` as JSON; 404 for a key that names none."""
    if key not in BUILT_IN:
        raise refusal(404, {"error": f"no view named {key}"})
    template, shaper = BUILT_IN[key]
    at = position()  # before the rows: a change after it is replayed, none is missed
    selection = selection_of(TaskListRequest(), feed, now)
    listed, _ = feed.summaries(selection, _EVERY, worked, skip={"finishedDependencies"})  # SQL reads it per row
    machines = drawn(feed.machines)
    names = {state["id"]: state["name"] for state in machines[0]["states"]}
    roles = feed.roles.wire()
    cards = [_card(task) for task in from_json(listed)]
    columns, off = SHAPERS[shaper](cards, [(state, names[state]) for state in feed.roles.lanes])
    model = {
        "taskPrefix": prefix,
        "roles": roles,
        "machines": machines,
        "columns": columns,
        "off": off,
        **_done(feed, now),
    }
    head = to_json({"view": key, "template": template, "shaper": shaper, "position": at})
    return b'%s,"model":%s,"rows":%s}}' % (head[:-1], to_json(model)[:-1], _rows(feed))


def _card(task: dict[str, Any]) -> dict[str, Any]:
    """The drawn fields of a Task's Summary, an empty one left out: the page reads a missing field as empty."""
    card = {
        name: value for name, value in task.items() if (value or value is False or value == 0) and name not in _UNDRAWN
    }
    if not task["rel"]["pull_requests"]:
        del card["rel"]
    return card


def _done(feed: BoardFeed, now: float) -> dict[str, Any]:
    """The finished Tasks the Board no longer lists: the last day's, each milestone's count and today's archives."""
    data = {"settled": feed.settled(), "now": now, "roles": {"done": feed.roles.done}}
    counts = milestone_done({**data, "milestone_done": feed.milestone_counts()})
    return {
        "settled": [{"id": task, **entry} for task, entry in recent_settled(data).items()],
        "milestoneDone": [{"milestone": milestone, "done": done} for milestone, done in counts.items()],
        "archivedToday": feed.archived_today(),
    }


def _rows(feed: BoardFeed) -> bytes:
    # SQLite writes them, each trail already cut: decoding every step of every row outlasts the read's 50 ms budget
    found = (feed.machine_array(_ROW, machine, _TRAIL)[0][1:-1] for machine in _ROW_MACHINES)
    return f"[{','.join(rows for rows in found if rows)}]".encode()
