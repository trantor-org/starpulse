"""The Tasks in the shape a list answers: SQL writes each row's JSON and the feed adds the fields it alone holds."""

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic_core import from_json, to_json

from starpulse.board.model.feed.shared import DELIVERS
from starpulse.board.model.feed.views import ViewMethods, _project, assigned
from starpulse.contracts.requests.filters import Term
from starpulse.contracts.values.state_values import Role
from starpulse.event_log.readmodel.changes import Change, outdated
from starpulse.event_log.readmodel.hot_sql import (
    CARD_JSON,
    EDITABLE_OF_KEY,
    CardRow,
    Selection,
    Shape,
    card_of_key,
)

if TYPE_CHECKING:  # annotation only
    from starpulse.board.model.cells import Budgets, Cells
    from starpulse.machine_engine.model.state_roles import StateRoles


#: Runs a named phase of a read, which a caller that times its phases draws as a span.
Phase = Callable[[str], AbstractContextManager[object]]


def _unphased(name: str) -> AbstractContextManager[object]:
    return nullcontext()


def _fields(names: str, **nested: Shape) -> Shape:
    """A selection of `names`, each under its own or, as `key=name`, under `key`; a nested object's as `nested` gives it."""
    split = (each.partition("=") for each in names.split())
    return tuple((key, name or key, nested.get(key)) for key, _, name in split)


#: A Task's `BASIC` view under `/api/v1` (`contracts.api.dto.v1.tasks.TaskSummaryV1`).
V1_FIELDS = _fields(
    "id=uuid key title state previousLane assignee milestoneId tier type kind size followsId followsKey timeBudget source "
    "model effort labels dependencies createdOn=created enteredOn=entered updatedOn=updatedAt workable awaiting blockedReason frozen "
    "startCriteria pauseReason rel=relV1 stateTime completedOn=completeTime archivedOn=archiveTime etag",
    dependencies=_fields("kind taskId taskKey taskTitle taskState criterion question source done"),
    frozen=_fields("by at reason"),
    awaiting=_fields("event pr"),
)
#: A Task as its change stream sends it (`TaskStreamedV1`): no `etag`, and of the Start Criteria the open event waits alone.
#: Both are large text that no reader of a stream or a list uses, so neither builds them.
V1_STREAMED = tuple(
    (key, "openWaits" if name == "startCriteria" else name, nested) for key, name, nested in V1_FIELDS if name != "etag"
)
#: A Task as a list answers it (`TaskListedV1`): no dependencies, which are slow to build and `/api/v1/taskRelations` answers.
V1_LISTED = tuple(field for field in V1_STREAMED if field[1] != "dependencies")
#: The fields only the feed holds, of those `_card_field` draws; SQL writes the rest of a selection.
_HELD = frozenset({"awaiting", "blockedReason", "pauseReason"})
#: The fields the feed draws from a Task's kind, size and holder.
_DRAWN = frozenset({"model", "effort", "timeBudget"})
_SHAPES = {name: shape for _, name, shape in V1_FIELDS}
#: What the store's writer reads a Task it wrote with, sent with the write (`EditTask.queries`) so it keeps no copy.
WRITER_QUERIES = {"card": card_of_key(V1_FIELDS), "editable": EDITABLE_OF_KEY}


class SummaryMethods(ViewMethods):
    _roles: StateRoles  # `BoardFeed` sets these
    _default_profiles: Cells
    _time_budgets: Budgets
    _activity: Callable[[str, str], dict[str, Any]]

    def summary_rows(
        self,
        selection: Selection,
        limit: int,
        after: tuple[float, str] | None = None,
        phase: Phase = _unphased,
        shape: Shape = V1_FIELDS,
    ) -> tuple[list[bytes], tuple[float, str] | None]:
        """Up to `limit` of the Tasks `selection` keeps past `after`, each one's JSON object in `shape`, and the `after` of
        the following page, None when this is the last. `phase` runs the page's SQL (`page`) and the fields only the feed
        holds (`held_fields`)."""
        with phase("page"):
            rows = self._read_model.page(
                self._roles.resting_end or "",
                tuple(f for f in shape if f[1] in CARD_JSON),
                selection,
                limit=limit + 1,  # one past the page says whether another follows
                after=after,
                attention=self._roles.meant(Role.ATTENTION) or "",
            )
        following = None
        if len(rows) > limit:
            rows = rows[:limit]
            ordered = "archiveTime" if selection.by_archival and selection.newest_first else "updatedAt"
            at = next(key for key, name, _ in shape if name == ordered)
            following = (datetime.fromisoformat(from_json(rows[-1].card)[at]).timestamp(), rows[-1].id)
        with phase("held_fields"):
            lane = self._roles.meant(
                Role.WORKING
            )  # read once: it walks the machine's states, and a page holds hundreds of rows
            held = tuple(name for _, name, _ in shape if name in _HELD | _DRAWN)
            return self._with_held(rows, lane, held), following

    def answered_task(self, answer: Mapping[str, Any]) -> bytes:
        """The Task the store's writer answered a write with (`{card, row, etag}`), in `V1_FIELDS` as `summary_rows`
        gives it, reading nothing."""
        card = b'%s,"etag":"%s"}' % (answer["card"][:-1].encode(), answer["etag"].encode())
        held = tuple(name for _, name, _ in V1_FIELDS if name in _HELD | _DRAWN)
        return self._with_held([CardRow(card, *answer["row"])], self._roles.meant(Role.WORKING), held)[0]

    def _with_held(self, rows: Sequence[Any], working: str | None, names: tuple[str, ...]) -> list[bytes]:
        """Each row's card with the held fields `names` added."""
        # a few dozen profiles over hundreds of rows: each draw holds Python's lock, which parallel reads wait on
        alike: dict[tuple[Any, ...], bytes] = {}
        cards = []
        for row in rows:
            # a row with any of these draws its own; any other, from its profile alone
            if row.ask or row.awaited or row.refused:
                fields = self._held_fields(row, working, names)
            elif (fields := alike.get(profile := (row.model, row.effort, row.kind, row.size))) is None:
                fields = alike[profile] = self._held_fields(row, working, names)
            # the card less its `}`, then the held fields' object less its `{`
            cards.append(row.card[:-1] + b"," + fields)
        return cards

    def announced(self, changes: list[Change]) -> list[Change]:
        """`changes` with each Task one that lacks it carrying `listed`: the Task's `V1_STREAMED` and what a filter reads
        beyond the card, so no stream reads the store to send it."""
        lacking = {data["id"] for kind, data in changes if outdated(kind, data)}
        if not lacking:
            return changes
        cards, _ = self.summary_rows(Selection(ids=lacking), len(lacking), shape=V1_STREAMED)
        facts = self._read_model.filter_facts(lacking)
        listed = {card["key"]: facts[card["key"]] | {"card": card} for card in map(from_json, cards)}
        return [
            (kind, data | {"listed": listed.get(data["id"])} if outdated(kind, data) else data)
            for kind, data in changes
        ]

    def summary_count(self, selection: Selection) -> int:
        """How many Tasks `selection` keeps."""
        return self._read_model.count(self._roles.resting_end or "", selection)

    def relations(
        self, groups: Sequence[Sequence[Term]], after: tuple[str, int, str, str] | None, limit: int
    ) -> list[dict[str, Any]]:
        """At most `limit` Task relations `groups` keep that follow the place `after`, each under the response's field
        names, with `done` as stored."""
        return self._read_model.relations(groups, after, limit)

    def relation_count(self, groups: Sequence[Sequence[Term]]) -> int:
        """How many Task relations `groups` keep."""
        return self._read_model.relation_count(groups)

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

    def time_budgets(self, kind: str) -> dict[str, float]:
        """The seconds a task of `kind` is meant to take in the working lane, by size; empty for a kind with none."""
        return {size: minutes * 60 for size, minutes in self._time_budgets.get(kind, {}).items()}

    def default_profiles(self, kind: str) -> Mapping[str, Mapping[str, str]]:
        """The `model` and `effort` a task of `kind` draws by default, by size; empty for a kind with none."""
        return self._default_profiles.get(kind, {})

    def _held_fields(self, row: Any, working: str | None, names: tuple[str, ...]) -> bytes:
        """The fields only the feed holds, as the rest of a JSON object: `_card_field`'s, but model and effort drawn
        together, since a page holds hundreds of rows."""
        held = row.lane == working and bool(row.assignee)
        model, effort = assigned(
            {"model": row.model, "effort": row.effort, "kind": row.kind, "size": row.size}, self._default_profiles
        )
        budget = self.time_budget(row.kind, row.size)
        drawn = {"model": model, "effort": effort, "timeBudget": budget}
        fields: dict[str, Any] = {}
        for name in names:
            fields[name] = drawn[name] if name in drawn else _project(self._card_field(name, row, held), _SHAPES[name])
        return to_json(fields)[1:]
