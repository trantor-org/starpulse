"""`GET /api/views/{key}/model`: the View model of a built-in View, built by the view query its Template names."""

import threading
from collections.abc import Callable, Mapping
from typing import Any

from pydantic_core import from_json, to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.feed.summaries import SUMMARY_FIELDS, Worked
from starpulse.contracts.api.dto.errors import NotHere, NoView
from starpulse.contracts.api.dto.requests import TaskListRequest
from starpulse.contracts.api.dto.view_model import ClustersModel, JobsChange, JobsModel
from starpulse.contracts.stamps import iso
from starpulse.machine_engine.model.machine_ties import derive
from starpulse.views.application.queries.jobs_read import read_jobs, read_week
from starpulse.views.application.queries.task_list import selection_of
from starpulse.views.model import star_map
from starpulse.views.model.board_layout import board_layout
from starpulse.views.model.clusters import fold_clusters
from starpulse.views.model.encoding import milestone_done, recent_settled
from starpulse.views.model.kanban_derived import kanban_derived
from starpulse.views.model.machine_shape import drawn
from starpulse.views.model.progress_level import progress_model
from starpulse.views.model.review_level import review_level
from starpulse.views.model.treemap import outline
from starpulse.views.model.view_queries import group_by_state, job_rows, list_jobs

#: The built-in Views by key, each with the Template that draws it and the view query that Template names.
BUILT_IN = {
    "kanban": ("kanban", "group-by-state"),
    "star-map": ("star-map", "layout"),
    "jobs": ("jobs", "list"),
    "clusters": ("clusters", "clusters"),
    "in-progress": ("star-map", "in-progress"),  # lane-rule: the key of a view's URL, no lane
}
#: The machines whose rows a Card's status line reads, and the newest trail steps each row carries.
_ROW_MACHINES = ("harness", "ci")
_TRAIL = 5
#: The Star Map's first frame: the board's tasks where they stand, and the moves of the last hour, which the Recent rail lists.
_HOUR = 3600.0
#: A row's last hour of steps, which the Recent rail lists.
_MOVE = (
    ("machine", "machine", None),
    ("task", "task", None),
    ("trail", "trail", tuple((name, name, None) for name in ("state", "event", "at"))),
)
_ROW = (
    *((name, name, None) for name in ("machine", "id", "title", "model", "task", "state", "steps", "active")),
    ("trail", "trail", tuple((name, name, None) for name in ("state", "event", "at", "id"))),
)
#: More Tasks than a Board holds: a view draws every Task the list keeps.
_EVERY = 1_000_000
#: The Summary's fields the In Progress level reads of a Task.
_READ = frozenset({"id", "state", "phase", "substate", "skill"})
#: The Summary's fields it does not, which SQL then does not write.
_UNREAD = frozenset(name for _, name, _ in SUMMARY_FIELDS) - _READ
#: The Summary's fields no Card draws.
_UNDRAWN = frozenset({"uuid", "key", "updatedAt", "finishedDependencies", "profile", "kind", "size", "follows"})
#: The fields SQL reads for each row, a view that draws none of them skips.
_SKIPPED = frozenset({"finishedDependencies", "criteria"})


def view_model(
    key: str, feed: BoardFeed, worked: Worked, now: float, prefix: str, position: Callable[[], int]
) -> bytes:
    """The View model of the built-in View `key` as JSON; 404 for a key that names none."""
    if key not in BUILT_IN:
        raise NoView(name=key).refused()
    template, query = BUILT_IN[key]
    at = position()  # before the rows: a change after it is replayed, none is missed
    if query == "list":
        head = {"view": key, "template": template, "position": at}
        return to_json(
            {**head, "model": jobs_model({**read_jobs(feed, now), "week": read_week(feed, now)})}, by_alias=True
        )
    if query == "in-progress":  # lane-rule: the view query's name, no lane
        return _progress(key, template, at, feed, now)
    selection = selection_of(TaskListRequest(), feed, now)
    listed, _ = feed.summaries(selection, _EVERY, worked, skip=_SKIPPED)
    machines = drawn(feed.machines)
    names = {state["id"]: state["name"] for state in machines[0]["states"]}
    if query == "clusters":
        closed = frozenset(role for role in (feed.roles.done, feed.roles.final) if role)
        folded = fold_clusters(from_json(listed), names, closed)
        outline(folded)
        model = ClustersModel.model_validate(folded)
        return to_json({"view": key, "template": template, "position": at, "model": model}, by_alias=True)
    roles = feed.roles.wire()
    cards = [_card(task) for task in from_json(listed)]
    finished = _done(feed, now)
    model = {"taskPrefix": prefix, "roles": roles, "machines": machines, **finished}
    if query == "layout":
        # what the first frame draws and no row: every card as a star with its step, the rows counted at each machine's
        # state, and the last hour's steps; a level's rows and a task's whole trail are their own reads (`machine_rows`,
        # `task_rows`)
        review = review_level(machines[0], feed.roles.review, feed.roles.working)
        lanes = {card["id"]: card["state"] for card in cards}
        places = feed.places()
        found = star_map.steps(places, {machine["name"]: machine for machine in machines}, lanes)
        stars = [{**card, "step": _step(found.get(card["id"]))} for card in cards]
        recent = star_map.moves(from_json(feed.machine_array(_MOVE, recent=(_HOUR, _HOUR), live=False)[0]))
        model |= {
            "layout": board_layout(feed.machines, roles.get("lanes")),
            "review": review,
            "stars": stars,
            "counts": star_map.counts(places, lanes),
            "recent": recent,
        }
        return b'%s,"model":%s}' % (to_json({"view": key, "template": template, "position": at})[:-1], to_json(model))
    columns, off = group_by_state(cards, [(state, names[state]) for state in feed.roles.lanes])
    model |= {"columns": columns, "off": off, **kanban_derived(cards, roles, _done_by_milestone(finished))}
    rows = _rows(feed, _ROW_MACHINES, _TRAIL)
    head = to_json({"view": key, "template": template, "position": at})
    return b'%s,"model":%s,"rows":%s}}' % (head[:-1], to_json(model)[:-1], rows)


def task_step(task: str, lane: str, feed: BoardFeed) -> bytes:
    """`task`'s step (`star_map.steps`) on the Board state `lane` as JSON, null when it has none: what a change of the
    Star Map's stream carries for the Task it moved."""
    machines = {machine["name"]: machine for machine in drawn(feed.machines)}
    return to_json(_step(star_map.steps(feed.places(task=task), machines, {task: lane}).get(task)))


def star_map_counts(feed: BoardFeed, worked: Worked, now: float) -> bytes:
    """The Star Map's `counts` of the Board as it is now, as JSON: what each change of its stream carries, whole."""
    listed, _ = feed.summaries(selection_of(TaskListRequest(), feed, now), _EVERY, worked, skip=_UNREAD)
    lanes = {task["id"]: task["state"] for task in from_json(listed)}
    return to_json(star_map.counts(feed.places(), lanes))


def star_map_change(counts: Callable[[int], bytes], feed: BoardFeed) -> Callable[[int, str], bytes]:
    """What each change of the Star Map's stream carries besides its Task: the `counts` as of the change (`counts`, which
    every viewer shares) and the changed Task's `step`."""

    def beside(position: int, task: str) -> bytes:
        lane = (feed.task(task, lean=True) or {}).get("state", "")
        return b',"counts":%s,"step":%s' % (counts(position), task_step(task, lane, feed))

    return beside


def _step(found: dict | None) -> dict | None:
    return found and {**found, "at": iso(found["at"])}


def machine_rows(machine: str, feed: BoardFeed, position: Callable[[], int]) -> bytes:
    """The rows a Star Map level opened on `machine` draws: its own and those of every machine nested below it, each
    trail cut to the last hour's steps; 404 for a name no drawn machine has."""
    flows = [{"name": m["name"], "machine": m, "agents": []} for m in drawn(feed.machines)]
    nested = derive(flows, 0.0)
    if machine not in nested:
        raise NotHere(noun="machine", ref=machine, known=sorted(nested)).refused()
    at = position()
    rows = _rows(feed, (machine, *nested[machine]["nested"]), None, recent=(None, _HOUR))
    return _rows_model(at, rows)


def task_rows(task: str, feed: BoardFeed, position: Callable[[], int]) -> bytes:
    """One task's rows on every machine, each trail whole: the path and steps a hover or a click on it draws; 404 for a
    subject with no row that names no open Board task."""
    at = position()
    rows, count = feed.machine_array(_ROW, task=task)
    if not count and feed.task(task, lean=True) is None:
        raise NotHere(noun="task", ref=task).refused()
    return _rows_model(at, rows.encode())


def _rows_model(at: int, rows: bytes) -> bytes:
    head = to_json({"view": "star-map", "template": "star-map", "position": at})
    return b'%s,"model":{"rows":%s}}' % (head[:-1], rows)


def _progress(key: str, template: str, at: int, feed: BoardFeed, now: float) -> bytes:
    """The In Progress level's model: the working Tasks' phase, skill and substate are all it reads of a Task."""
    working = feed.roles.working
    cards = []
    if working:
        selection = selection_of(TaskListRequest(state=working), feed, now)
        listed, _ = feed.summaries(selection, _EVERY, lambda *_: {}, skip=_UNREAD)
        cards = from_json(listed)
    return to_json(
        {"view": key, "template": template, "position": at, "model": progress_model(feed, cards)}, by_alias=True
    )


class KanbanDerivedValues:
    """The Kanban's derived values as JSON, rebuilt once for every change up to the stream position it was built at: the
    changes of every viewer between two rebuilds share one, and none keeps a value of its own."""

    def __init__(self, build: Callable[[], bytes], position: Callable[[], int]) -> None:
        self._build, self._position, self._lock = build, position, threading.Lock()
        self._at, self._body = -1, b""

    def after(self, position: int) -> bytes:
        """The values as of change `position` or later, each whole."""
        with self._lock:
            if self._at < position:
                at = self._position()  # before the rows: a change after it finds the values stale and builds again
                self._body, self._at = self._build(), max(at, position)
            return self._body


def kanban_derived_body(feed: BoardFeed, worked: Worked, now: float) -> bytes:
    """The Kanban's derived values of the Board as it is now, as JSON."""
    listed, _ = feed.summaries(selection_of(TaskListRequest(), feed, now), _EVERY, worked, skip=_SKIPPED)
    cards = [_card(task) for task in from_json(listed)]
    return to_json(kanban_derived(cards, feed.roles.wire(), _done_by_milestone(_done(feed, now))), by_alias=True)


def _done_by_milestone(finished: Mapping[str, Any]) -> dict[str, int]:
    return {row["milestone"]: row["done"] for row in finished["milestoneDone"]}


def jobs_model(listed: Mapping[str, Any]) -> JobsModel:
    """The Jobs View model of the `dags` of the Run read model and the `domains`, `cues`, `pools` and `error` beside them, and the `week`:
    each job's statistics by name, which StarPulse computes from the runs."""
    built = list_jobs(listed["dags"], listed["domains"], listed["week"])
    beside = {name: listed[name] for name in ("domains", "cues", "pools", "error")}
    return JobsModel.model_validate({**built, **beside})


def job_change(feed: BoardFeed, at: int, name: str, data: Mapping[str, Any]) -> bytes | None:
    """The `JobsChange` the change `name` of the runs makes at stream position `at`: for a `runs` change, the rows of the
    jobs it names in `changed`, read from the Run read model, with the pools and error of `feed`; for an `error` change, no
    row, as only an instance's error changes, the pools of `feed` and the error it carries; none for any other change."""
    if name not in ("runs", "error"):
        return None
    if name == "runs":
        names = data.get("changed", ())
        listed = read_jobs(feed, names=names)
        rows, beside = job_rows(listed["dags"], listed["domains"], read_week(feed, names=names)), listed
    else:
        rows, beside = [], {**feed.jobs_beside(), "error": data["error"]}
    change = JobsChange.model_validate(
        {"position": at, "rows": rows, "pools": beside["pools"], "error": beside["error"]}
    )
    return to_json(change, by_alias=True)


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


def _rows(
    feed: BoardFeed,
    machines: tuple[str, ...] | None,
    trail: int | None,
    recent: tuple[float | None, float | None] | None = None,
) -> bytes:
    # SQLite writes them, each trail already cut: decoding every step of every row outlasts the read's 50 ms budget
    found = (feed.machine_array(_ROW, machine, trail, recent=recent)[0][1:-1] for machine in machines or (None,))
    return f"[{','.join(rows for rows in found if rows)}]".encode()
