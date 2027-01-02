"""`GET /api/v1/tasks` and `/api/v1/tasks/{id}`: a page of Tasks a filter keeps, one Task, and one change to the list,
each Task in the `BASIC` view or in `FULL`, which adds what the Task owns in as many reads for a page as for one."""

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import TypeAdapter
from pydantic_core import from_json, to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.feed.summaries import V1_FIELDS, V1_LISTED, Phase
from starpulse.contracts.api.declared import PAGE_SIZE
from starpulse.contracts.api.dto.errors import NotHere
from starpulse.contracts.api.dto.v1.tasks import (
    TaskListRequestV1,
    TaskOwnedListedV1,
    TaskOwnedV1,
    TaskStreamRequestV1,
    View,
)
from starpulse.event_log.readmodel.changes import TASK_CHANGES, Outdated, outdated
from starpulse.event_log.readmodel.hot_sql import Selection
from starpulse.event_log.schema.stamps import iso
from starpulse.harness.model.harnesses import Harnesses
from starpulse.machine_engine.model.transitions import Table
from starpulse.sessions.profile import Default, off_default
from starpulse.views.application.queries.page_tokens import page_place, page_token
from starpulse.views.application.queries.task.detail import incident_row, owned_fields
from starpulse.views.application.queries.task.filter import filtered, keeps

#: The most Tasks each view answers at once, held low enough to stay inside the 200 ms budget.
MAX_TASKS = {"BASIC": 250, "FULL": 5}
#: A `pageToken`'s parts: the time and key the page ended on, and its filter.
_TOKEN = TypeAdapter(tuple[float, str, str])

#: What each Task keyed owns, as its record names it, with its `planRevisions`, `stateTimes` and `sessions`, and its
#: `comments` as a list serves them.
Records = Callable[..., Any]
#: What the one Task keyed owns, as `Records` names it, without its `comments`.
Owned = Callable[[str], Any]


class TaskViews:
    """The Task reads of `/api/v1` over one server's feed and record readers."""

    def __init__(
        self,
        feed: BoardFeed,
        records: Records,
        owned: Owned,
        harnesses: Callable[[], Harnesses | None],
    ) -> None:
        self._feed, self._records, self._owned, self._harnesses = feed, records, owned, harnesses

    def page(
        self,
        asked: TaskListRequestV1,
        position: Callable[[], int],
        rows: Callable[[int], None],
        phase: Phase,
    ) -> bytes:
        """The page `asked` for as its JSON bytes; `rows` is told how many Tasks it holds and `phase` runs each step of
        the read by name."""
        with phase("selection"):
            selection = filtered(asked.filter, self._feed)
            after = None
            if asked.pageToken:
                after = page_place(asked.pageToken, asked.filter, _TOKEN)[:2]
            at = position()  # before the rows are read: a change after it is replayed, none is missed
        size = min(asked.pageSize or PAGE_SIZE, MAX_TASKS[asked.view])
        shape = V1_FIELDS if asked.view == "FULL" else V1_LISTED
        cards, following = self._feed.summary_rows(selection, size, after, phase=phase, shape=shape)
        rows(len(cards))
        if asked.view == "FULL":
            with phase("owned_fields"):
                cards = [to_json(task) for task in self._full(cards, self._records, listed=True)]
        with phase("encode"):
            token = to_json(page_token(following, asked.filter) if following else "")
            # a first page with none following holds every match: a count would be one more statement for the same number
            total = len(cards) if after is None and not following else self._feed.summary_count(selection)
            return b'{"tasks":[%s],"nextPageToken":%s,"totalSize":%d,"position":%d}' % (
                b",".join(cards),
                token,
                total,
                at,
            )

    def one(self, key: str, view: View) -> bytes:
        """The Task keyed `key` as its JSON bytes, archived or long done; a 404 for one with no row."""
        return to_json(self.full(key)) if view == "FULL" else self._card(key)

    def full(self, key: str, record: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """The `FULL` Task `one` answers, unencoded, for a read that puts it in a larger answer; such a read that holds
        the fields of the Task's `record` passes them, and no record is read."""

        def records(_: list[str]) -> dict[str, Any]:
            return {key: self._owned(key) if record is None else record}

        return self._full([self._card(key)], records, listed=False)[0]

    def cards(self, keys: Sequence[str]) -> list[bytes]:
        """The `BASIC` Task of each of `keys` as its JSON bytes, in their order, all read together; a 404 for the first
        with no row."""
        if not keys:
            return []
        found, _ = self._feed.summary_rows(Selection(ids=keys), len(keys), shape=V1_FIELDS)
        by_key = {from_json(card)["key"]: card for card in found}
        if missing := next((key for key in keys if key not in by_key), None):
            raise NotHere(noun="task", ref=missing).refused()
        return [by_key[key] for key in keys]

    def _card(self, key: str) -> bytes:
        return self.cards([key])[0]

    def _links(self, task: str, record: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The session links of `record`, each marked when it runs off the task's default."""
        links = record["sessions"]
        if not any(link["model"] for link in links):
            return links
        default, harnesses = Default(*self._feed.default_profile(task)), self._harnesses()
        return [
            link | {"offDefault": off_default(harnesses, link["harness"], link["model"], link["effort"], default)}
            for link in links
        ]

    def _full(self, cards: list[bytes], read: Records, *, listed: bool) -> list[dict[str, Any]]:
        """Each `BASIC` card with what its Task owns, as `read` gives its records, and in a list its comments."""
        found = [from_json(card) for card in cards]
        keys = {card["key"]: card["id"] for card in found}
        records = read(list(keys))
        incidents = {key: held for key, record in records.items() if (held := incident_row(record, []))}
        fixes = self._feed.delivered_of({key: keys[key] for key in incidents}) if incidents else {}
        parked = [each["key"] for held in incidents.values() for each in held["parked"]]
        uuids = self._feed.uuids(parked) if parked else {}
        full = []
        for card in found:
            key, record = card["key"], records[card["key"]]
            incident = None
            if held := incidents.get(key):
                stored = [each["key"] for each in held["parked"] if each["key"] in uuids]
                incident = {name: held[name] for name in ("source", "finders", "topic", "failingPull")} | {
                    "openedOn": held["openedAt"],
                    "fixPulls": fixes.get(key, []),
                    "parkedIds": [uuids[task] for task in stored],
                    "parkedKeys": stored,
                }
            fields = owned_fields(record)
            if listed:
                fields["comments"] = record["comments"]
            shape = TaskOwnedListedV1 if listed else TaskOwnedV1
            owned = shape.model_validate(
                {name: fields[name] for name in shape.model_fields if name in fields}
                | {name: record.get(name) or "" for name in ("impact", "urgency")}
                | {name: record[name] for name in ("planRevisions", "stateTimes")}
                | {"kind": record.get("kind"), "rel": {"sessions": self._links(key, record), "incident": incident}}
            ).model_dump(mode="json", by_alias=True)
            full.append(card | owned | {"rel": card["rel"] | owned["rel"]})
        return full


class TaskChangesV1:
    """What a stream of the Tasks `asked.filter` keeps sends for each change of the Board: a `TaskChangeV1`, from what
    the change carries alone, with no read of the store."""

    def __init__(self, asked: TaskStreamRequestV1, feed: BoardFeed) -> None:
        self._feed, self._filter = feed, asked.filter
        self._selection()  # a filter the list refuses is refused before the stream opens

    def change(self, position: int, kind: str, data: dict) -> bytes | None:
        """The `TaskChangeV1` at `position` as JSON: a Task's card, or none for the page to remove one the filter no
        longer keeps; a move of a Task it keeps. A move that can change whether a `machineStateId` filter keeps the Task
        is its card or removal too. None for any other change."""
        if kind not in TASK_CHANGES:
            return None
        if outdated(kind, data):
            raise Outdated
        # a Task with no row or no UUID has nothing to name it by
        if not (listed := data["listed"]) or not (uuid := listed["card"]["id"]):
            return None
        selection = self._selection()
        kept = keeps(selection, listed, self._feed.roles.resting_end or "")
        if kind == "move" and not self._replaces(selection, data["machine"]):
            return _change(position, uuid, to_json({"taskId": uuid} | self._moved(data)), b"null") if kept else None
        return _change(position, uuid, b"null", to_json(listed["card"]) if kept else b"null")

    def _replaces(self, selection: Selection, machine: str) -> bool:
        """Whether a step on `machine` can put a Task in or out of `selection` with no change of its row: it filters on
        `machineStateId`, and a link opens `machine` under a state."""
        if not any(term.field == "machineStateId" for group in selection.terms for term in group):
            return False
        return any(
            link["machine"] == machine
            for definition in self._feed.machines.values()
            for link in definition.get("submachines", ())
        )

    def _selection(self) -> Selection:
        return filtered(self._filter, self._feed)

    def _moved(self, data: dict) -> dict:
        """The move a `move` change holds, but the task it names."""
        machine, trail = data["machine"], data["agent"]["trail"]
        step = trail[-1]
        before = trail[-2]["state"] if len(trail) > 1 else Table(self._feed.machines[machine]).initial
        moved = {"machine": machine, "event": step["event"], "from": before}
        if named := step.get("id"):
            moved["id"] = named  # a ci step's names the pull request it moved
        return moved | {"to": step["state"], "at": iso(step["at"])}


def _change(position: int, task: str, event: bytes, card: bytes) -> bytes:
    return b'{"position":%d,"id":%s,"event":%s,"card":%s}' % (position, to_json(task), event, card)
