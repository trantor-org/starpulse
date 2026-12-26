"""The Tasks in the Summary shape, the fixed one a list answers: SQL writes each row's JSON and the feed adds the fields
it alone holds."""

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic_core import from_json, to_json

from starpulse.board.model.feed.shared import DELIVERS
from starpulse.board.model.feed.views import ViewMethods, _project, assigned
from starpulse.event_log.readmodel.hot_sql import CARD_JSON, Selection, Shape

if TYPE_CHECKING:  # annotation only
    from starpulse.board.model.cells import Budgets, Cells
    from starpulse.machine_engine.model.state_roles import StateRoles


#: The `seconds` and count of the closed stays each named Task made in a lane (`HistoryStore.worked`).
Worked = Callable[[Sequence[str], str | None], Mapping[str, Mapping[str, Any]]]
#: Runs a named phase of a read, which a caller that times its phases draws as a span.
Phase = Callable[[str], AbstractContextManager[object]]


def _unphased(name: str) -> AbstractContextManager[object]:
    return nullcontext()


def _fields(names: str, **nested: Shape) -> Shape:
    """A selection of `names`, each under its own or, as `key=name`, under `key`; a nested object's as `nested` gives it."""
    split = (each.partition("=") for each in names.split())
    return tuple((key, name or key, nested.get(key)) for key, _, name in split)


#: The fields of a Task in the Summary shape (`contracts.api.dto.task_list.TaskSummary`), the same for every list.
SUMMARY_FIELDS = _fields(
    "id uuid key title state previousLane assignee milestone tier type size source model effort labels dependencies "
    "created entered updatedAt workable awaiting blockedReason frozen startCriteria pauseReason rel stateTime "
    "completeTime archiveTime timeBudget",
    dependencies=_fields("kind task criterion question source done", task=_fields("id key")),
    frozen=_fields("by at reason"),
    awaiting=_fields("event pr"),
) + (("follows", "followsKey", None),)  # null when unset: the Task's `follows` card field answers an empty string
#: A Task's `BASIC` view under `/api/v1` (`contracts.api.dto.v1_tasks.TaskSummaryV1`).
V1_FIELDS = _fields(
    "id=uuid key title state previousLane assignee milestoneId tier type size followsId followsKey timeBudget source "
    "model effort labels dependencies createdOn=created enteredOn=entered updatedOn=updatedAt workable awaiting frozen "
    "startCriteria pauseReason rel=relV1 stateTime completedOn=completeTime archivedOn=archiveTime etag",
    dependencies=_fields("kind taskId taskKey taskTitle taskState criterion question source done"),
    frozen=_fields("by at reason"),
    awaiting=_fields("event pr"),
)
#: Its list form (`TaskListedV1`): no `etag`, and of the Start Criteria the open event waits alone. Both are large text
#: that no list reader uses, so a page does not build them.
V1_LISTED = tuple(
    (key, "openWaits" if name == "startCriteria" else name, nested) for key, name, nested in V1_FIELDS if name != "etag"
)
#: What the Star Map's first draw shows of an open Task, and of one archived, beside the `model` `map_tasks` adds
#: (`contracts.api.dto.v1.StarMapV1`).
STAR_MAP_OPEN = _fields("key state createdOn=created enteredOn=entered frozen", frozen=_fields("by at reason"))
STAR_MAP_ARCHIVED = _fields("key state createdOn=created completedOn=completeTime archivedOn=archiveTime")
#: Those past them a caller names in `also`, as the Detail does: what other contexts write of a Task.
OTHER_FIELDS = _fields(
    "phase substate skill kind impact urgency finishedDependencies waitingForRoom worked sessionActivity planRevisions "
    "stateTimes",
    skill=_fields("name states current next", next=_fields("kind name")),
    sessionActivity=_fields("state last_turn_at"),
)
#: The fields only the feed holds, of those `_card_field` draws; SQL writes the rest of a selection.
_HELD = frozenset({"skill", "awaiting", "blockedReason", "waitingForRoom", "pauseReason", "sessionActivity"})
#: The fields the feed draws from a Task's kind, size and holder.
_DRAWN = frozenset({"model", "effort", "timeBudget"})
_SHAPES = {name: shape for _, name, shape in SUMMARY_FIELDS + OTHER_FIELDS}


class SummaryMethods(ViewMethods):
    _roles: StateRoles  # `BoardFeed` sets these
    _default_profiles: Cells
    _time_budgets: Budgets
    _activity: Callable[[str, str], dict[str, Any]]

    if TYPE_CHECKING:  # `ReadMethods` defines it

        def done_since(self, now: float | None = None) -> float: ...

    def summaries(
        self,
        selection: Selection,
        limit: int,
        after: tuple[float, str] | None = None,
        also: tuple[str, ...] = (),
        worked: Worked | None = None,
    ) -> tuple[bytes, tuple[float, str] | None]:
        """Up to `limit` of the Tasks `selection` keeps past `after` in the Summary shape, as one JSON array, and the
        `after` of the following page, None when this is the last.
        `also` names `OTHER_FIELDS` to add, of which `worked` reads the closed stays of those in the
        working lane through `worked`."""
        items, following = self.summary_rows(selection, limit, after, also=also, worked=worked)
        return b"[%s]" % b",".join(items), following

    def summary_rows(
        self,
        selection: Selection,
        limit: int,
        after: tuple[float, str] | None = None,
        phase: Phase = _unphased,
        also: tuple[str, ...] = (),
        worked: Worked | None = None,
        shape: Shape = SUMMARY_FIELDS,
    ) -> tuple[list[bytes], tuple[float, str] | None]:
        """`summaries`, each Task's object apart, for a caller that counts them; `phase` runs the page's SQL (`page`) and the
        fields only the feed holds (`held_fields`); `shape` is each Task's."""
        fields = shape + tuple(field for field in OTHER_FIELDS if field[1] in also)
        with phase("page"):
            rows = self._read_model.page(
                self._roles.resting_end or "",
                self.done_since(),
                tuple(f for f in fields if f[1] in CARD_JSON),
                selection,
                limit=limit + 1,  # one past the page says whether another follows
                after=after,
                attention=self._roles.meant("attention") or "",
            )
        following = None
        if len(rows) > limit:
            rows = rows[:limit]
            ordered = "archiveTime" if selection.by_archival and selection.newest_first else "updatedAt"
            at = next(key for key, name, _ in fields if name == ordered)
            following = (datetime.fromisoformat(from_json(rows[-1].card)[at]).timestamp(), rows[-1].id)
        with phase("held_fields"):
            lane = self._roles.meant(
                "working"
            )  # read once: it walks the machine's states, and a page holds hundreds of rows
            working = [row.id for row in rows if row.lane == lane]
            stays = worked(working, lane) if worked and working else {}
            held = tuple(name for _, name, _ in fields if name in _HELD | _DRAWN)
            # each row's object less its `}`, then the held fields' object less its `{`
            return [
                row.card[:-1] + b"," + self._held_fields(row, lane, stays if worked else None, held) for row in rows
            ], following

    def map_tasks(self, selection: Selection, shape: Shape) -> bytes:
        """Every Task `selection` keeps, in the list's order, as the contents of a JSON array without its brackets: each
        Task's `shape` fields and `model`, the one a summary draws. `summary_rows` for a read that pages none, at a
        fraction of its time."""
        rows, profiles = self._read_model.every(self._roles.resting_end or "", self.done_since(), shape, selection)
        drawn: dict[tuple[Any, ...], bytes] = {}  # a few dozen kind, size and model sets over hundreds of Tasks
        tasks = []
        for row, profile in zip(rows, profiles, strict=True):
            if (model := drawn.get(held := tuple(profile))) is None:
                kind, size, own = held
                task = {"kind": kind, "size": size, "model": own}
                model = drawn[held] = to_json(assigned(task, self._default_profiles)[0])
            tasks.append(b'%s,"model":%s}' % (row[:-1], model))
        return b",".join(tasks)

    def summary_count(self, selection: Selection) -> int:
        """How many Tasks `selection` keeps."""
        return self._read_model.count(self._roles.resting_end or "", self.done_since(), selection)

    def etag(self, key: str) -> str | None:
        """The `etag` of the Task keyed `key`, None when no row holds it."""
        return self._read_model.etag(key)

    def uuids(self, keys: Collection[str]) -> dict[str, str]:
        """The UUID of each of the Tasks `keys` names, by key."""
        return self._read_model.uuids(keys)

    def delivered_of(self, keys: Mapping[str, str]) -> dict[str, list[str]]:
        """`delivered` of each Task in `keys` (by UUID) that delivers any, by key, read in one statement."""
        linked = self._pull_links([{"id": key, "uuid": uuid} for key, uuid in keys.items()])
        return {key: [url for role, url in links if role in DELIVERS] for key, links in linked.items()}

    def time_budget(self, kind: str | None, size: object) -> float | None:
        """The seconds a task of `kind` and `size` is meant to take in the working lane, None for a cell with none."""
        minutes = self._time_budgets.get(kind or "", {}).get(str(size))
        return minutes and minutes * 60

    def _held_fields(
        self, row: Any, working: str | None, stays: Mapping[str, Mapping[str, Any]] | None, names: tuple[str, ...]
    ) -> bytes:
        """The Summary fields only the feed holds, as the rest of a JSON object: `_card_field`'s, but model and effort
        drawn together, since a page holds hundreds of rows."""
        held = row.lane == working and bool(row.assignee)
        model, effort = assigned(
            {"model": row.model, "effort": row.effort, "kind": row.kind, "size": row.size}, self._default_profiles
        )
        budget = self.time_budget(row.kind, row.size)
        drawn = {"model": model, "effort": effort, "timeBudget": budget}
        fields: dict[str, Any] = {}
        if stays is not None:
            fields["worked"] = stays.get(row.id)
        for name in names:
            fields[name] = drawn[name] if name in drawn else _project(self._card_field(name, row, held), _SHAPES[name])
        return to_json(fields)[1:]
