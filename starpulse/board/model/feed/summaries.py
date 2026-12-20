"""The Tasks in the Summary shape, the fixed one a list answers: SQL writes each row's JSON and the feed adds the fields
it alone holds."""

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic_core import from_json, to_json

from starpulse.board.model.feed.views import ViewMethods, _project, assigned
from starpulse.event_log.readmodel.hot_sql import CARD_JSON, SUMMARY_ONLY, Selection, Shape

if TYPE_CHECKING:  # annotation only
    from starpulse.board.model.entry import Budgets, Cells
    from starpulse.machine_engine.model.state_roles import StateRoles


#: The `seconds` and count of the closed stays each named Task made in a lane (`HistoryStore.worked`).
Worked = Callable[[Sequence[str], str | None], Mapping[str, Mapping[str, Any]]]
#: Runs a named phase of a read, which a caller that times its phases draws as a span.
Phase = Callable[[str], AbstractContextManager[object]]


def _unphased(name: str) -> AbstractContextManager[object]:
    return nullcontext()


def _fields(names: str, **nested: Shape) -> Shape:
    """A selection of `names`, each under its own, a nested object's as `nested` gives it."""
    return tuple((name, name, nested.get(name)) for name in names.split())


#: The fields of a Task in the Summary shape (`contracts.api.dto.task_list.TaskSummary`), the same for every list.
SUMMARY_FIELDS = _fields(
    "id uuid key title state previousLane assignee milestone tier type size source model effort labels dependencies "
    "created entered updatedAt workable awaiting frozen startCriteria pauseReason rel stateTime completeTime "
    "archiveTime timeBudget",
    dependencies=_fields("kind task criterion question source done", task=_fields("id key")),
    frozen=_fields("by at reason"),
    awaiting=_fields("event pr"),
) + (("follows", "followsKey", None),)  # null when unset: the Task's `follows` card field answers an empty string
#: Those past them a caller names in `also`, as the Detail does: what other contexts write of a Task.
OTHER_FIELDS = _fields(
    "phase substate skill kind impact urgency finishedDependencies waitingForRoom worked sessionActivity",
    skill=_fields("name states current next", next=_fields("kind name")),
    sessionActivity=_fields("state last_turn_at"),
)
#: The fields only the feed holds, of those `_card_field` draws; SQL writes the rest of a selection.
_HELD = frozenset({"skill", "awaiting", "waitingForRoom", "pauseReason", "sessionActivity"})
_SHAPES = {name: shape for _, name, shape in SUMMARY_FIELDS + OTHER_FIELDS}


class SummaryMethods(ViewMethods):
    _roles: StateRoles  # `BoardFeed` sets these
    _default_profiles: Cells
    _time_budgets: Budgets
    _activity: Callable[[str], dict[str, Any]]

    if TYPE_CHECKING:  # `ReadMethods` defines it

        def done_since(self, now: float | None = None) -> float: ...

    def places(self) -> list[tuple[str, str, str, float]]:
        """Each row's machine, subject, state and the epoch it last moved (`ReadModel.places`): the rows a machine level
        draws, a live task's and those that moved since the done keep."""
        since = self.done_since()
        return self._read_model.places(since, self._roles.done, since)

    def summaries(
        self,
        selection: Selection,
        limit: int,
        after: tuple[float, str] | None = None,
        skip: Collection[str] = (),
        also: tuple[str, ...] = (),
        worked: Worked | None = None,
    ) -> tuple[str, tuple[float, str] | None]:
        """Up to `limit` of the Tasks `selection` keeps past `after` in the Summary shape, as one JSON array, and the
        `after` of the following page, None when this is the last. `skip` names fields the caller does not read, which SQL
        then does not write; `also` names `OTHER_FIELDS` to add, of which `worked` reads the closed stays of those in the
        working lane through `worked`."""
        items, following = self.summary_rows(selection, limit, after, skip, also=also, worked=worked)
        return f"[{','.join(items)}]", following

    def summary_rows(
        self,
        selection: Selection,
        limit: int,
        after: tuple[float, str] | None = None,
        skip: Collection[str] = (),
        phase: Phase = _unphased,
        also: tuple[str, ...] = (),
        worked: Worked | None = None,
    ) -> tuple[list[str], tuple[float, str] | None]:
        """`summaries`, each Task's object apart, for a caller that counts them; `phase` runs the page's SQL (`page`) and the
        fields only the feed holds (`held_fields`)."""
        fields = SUMMARY_FIELDS + tuple(field for field in OTHER_FIELDS if field[1] in also)
        with phase("page"):
            rows = self._read_model.page(
                self._roles.done or "",
                self.done_since(),
                tuple(f for f in fields if f[1] in CARD_JSON | SUMMARY_ONLY and f[1] not in skip),
                selection,
                limit=limit + 1,  # one past the page says whether another follows
                after=after,
                attention=self._roles.attention or "",
            )
        following = None
        if len(rows) > limit:
            rows = rows[:limit]
            following = (datetime.fromisoformat(from_json(rows[-1].card)["updatedAt"]).timestamp(), rows[-1].id)
        with phase("held_fields"):
            working = [row.id for row in rows if row.lane == self._roles.working]
            stays = worked(working, self._roles.working) if worked and working else {}
            held = tuple(name for _, name, _ in fields if name in _HELD)
            # each row's object less its `}`, then the held fields' object less its `{`
            return [
                row.card[:-1] + "," + self._held_fields(row, stays if worked else None, held) for row in rows
            ], following

    def assignees(self) -> list[str]:
        """Every id a task is held under."""
        return self._read_model.assignees()

    def summary_count(self, selection: Selection) -> int:
        """How many Tasks `selection` keeps."""
        return self._read_model.count(self._roles.done or "", self.done_since(), selection)

    def time_budget(self, kind: str | None, size: object) -> float | None:
        """The seconds a task of `kind` and `size` is meant to take in the working lane, None for a cell with none."""
        minutes = self._time_budgets.get(kind or "", {}).get(str(size))
        return minutes and minutes * 60

    def _held_fields(self, row: Any, stays: Mapping[str, Mapping[str, Any]] | None, names: tuple[str, ...]) -> str:
        """The Summary fields only the feed holds, as the rest of a JSON object: `_card_field`'s, but model and effort
        drawn together, since a page holds hundreds of rows."""
        held = row.lane == self._roles.working and bool(row.assignee)
        model, effort = assigned(
            {"model": row.model, "effort": row.effort, "kind": row.kind, "size": row.size}, self._default_profiles
        )
        budget = self.time_budget(row.kind, row.size)
        fields = {"model": model, "effort": effort, "timeBudget": budget}
        if stays is not None:
            fields["worked"] = stays.get(row.id)
        for name in names:
            fields[name] = _project(self._card_field(name, row, held), _SHAPES[name])
        return to_json(fields).decode()[1:]
