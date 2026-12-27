"""`GET /api/v1/tasks` and `/api/v1/tasks/{id}`: a page of Tasks a filter keeps, one Task, and one change to the list,
each Task in the `BASIC` view or in `FULL`, which adds what the Task owns in as many reads for a page as for one."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from pydantic import TypeAdapter
from pydantic_core import from_json, to_json
from sqlalchemy import Engine

from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.feed.summaries import V1_FIELDS, V1_LISTED, Phase
from starpulse.contracts.api.dto.errors import NotHere
from starpulse.contracts.api.dto.v1_tasks import (
    TaskListRequestV1,
    TaskOwnedListedV1,
    TaskOwnedV1,
    TaskStreamRequestV1,
    View,
)
from starpulse.contracts.requests.filters import Term
from starpulse.event_log import session_tasks
from starpulse.event_log.readmodel.hot_sql import Selection
from starpulse.event_log.stamps import iso
from starpulse.machine_engine.model.transitions import Table
from starpulse.views.application.queries.page_tokens import page_place, page_token
from starpulse.views.application.queries.task_detail import incident_row, owned_fields
from starpulse.views.application.queries.task_filter import filtered

#: The most Tasks each view answers at once, held low enough to stay inside the 50 ms budget, and how many when
#: `pageSize` names none.
MAX_TASKS = {"BASIC": 250, "FULL": 5}
_PAGE = 50
#: A `pageToken`'s parts: the time and key the page ended on, and its filter.
_TOKEN = TypeAdapter(tuple[float, str, str])
#: The filter fields a Task that left the Board no longer meets, having moved lanes and dropped its links.
_LEFT = ("state", "pull", "archived", "ended")

#: What each Task keyed owns but its comments, as its record names it, with its `planRevisions` and `stateTimes`.
Records = Callable[..., Any]
#: The comments of the Tasks keyed, as a list serves them.
Comments = Callable[..., Any]


class TaskViews:
    """The Task reads of `/api/v1` over one server's feed, record reader and history."""

    def __init__(self, feed: BoardFeed, records: Records, comments: Comments, history: Engine) -> None:
        self._feed, self._records, self._comments, self._history = feed, records, comments, history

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
        size = min(asked.pageSize or _PAGE, MAX_TASKS[asked.view])
        shape = V1_FIELDS if asked.view == "FULL" else V1_LISTED
        cards, following = self._feed.summary_rows(selection, size, after, phase=phase, shape=shape)
        rows(len(cards))
        if asked.view == "FULL":
            with phase("owned_fields"):
                cards = [to_json(task) for task in self._full(cards, listed=True)]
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

    def full(self, key: str) -> dict[str, Any]:
        """The `FULL` Task `one` answers, unencoded, for a read that puts it in a larger answer."""
        return self._full([self._card(key)], listed=False)[0]

    def _card(self, key: str) -> bytes:

        cards, _ = self._feed.summary_rows(Selection(ids=[key]), 1, shape=V1_FIELDS)
        if not cards:
            raise NotHere(noun="task", ref=key).refused()
        return cards[0]

    def _full(self, cards: list[bytes], *, listed: bool) -> list[dict[str, Any]]:
        """Each `BASIC` card with what its Task owns, and in a list its comments."""
        found = [from_json(card) for card in cards]
        keys = {card["key"]: card["id"] for card in found}
        records = self._records(list(keys))
        comments = self._comments(list(keys)) if listed else {}
        sessions = session_tasks.links_of(self._history, list(keys.values()))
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
                fields["comments"] = comments[key]
            shape = TaskOwnedListedV1 if listed else TaskOwnedV1
            owned = shape.model_validate(
                {name: fields[name] for name in shape.model_fields if name in fields}
                | {name: record.get(name) or "" for name in ("impact", "urgency")}
                | {name: record[name] for name in ("planRevisions", "stateTimes")}
                | {"kind": record.get("kind"), "rel": {"sessions": sessions.get(card["id"], []), "incident": incident}}
            ).model_dump(mode="json", by_alias=True)
            full.append(card | owned | {"rel": card["rel"] | owned["rel"]})
        return full


class TaskChangesV1:
    """What a stream of the Tasks `asked.filter` keeps sends for each change of the Board: a `TaskChangeV1`."""

    def __init__(self, asked: TaskStreamRequestV1, feed: BoardFeed) -> None:
        self._feed, self._filter, self._narrowed = feed, asked.filter, bool(asked.filter)
        self._selection()  # a filter the list refuses is refused before the stream opens

    def change(self, position: int, kind: str, data: dict) -> bytes | None:
        """The `TaskChangeV1` at `position` as JSON, or None when the change is none of a Task the list holds."""
        if kind not in ("task", "move") or not (uuid := self._feed.uuids([data["id"]]).get(data["id"])):
            return None  # a Task with no row has no UUID to name it by
        task = data["id"]
        selection = self._selection()
        if selection.ids is not None and task not in selection.ids:
            return None
        # naming ids reaches archived Tasks too, which the list asked for holds only when it names them itself
        narrowed = (selection.archived, selection.completed, selection.shelved, selection.ids)
        live = all(each is None for each in narrowed) and not selection.reaches_archived
        one = replace(selection, ids=[task], archived=False if live else selection.archived)
        if kind == "move":
            if not self._feed.summary_count(one):
                return None
            return _change(position, uuid, to_json({"taskId": uuid} | self._moved(data)), b"null")
        card = self._card(one)
        if not card and self._narrowed and not self._left(one):
            return None
        return _change(position, uuid, b"null", card or b"null")

    def _selection(self) -> Selection:
        return filtered(self._filter, self._feed)

    def _card(self, held: Selection) -> bytes:
        cards, _ = self._feed.summary_rows(held, 1, shape=V1_LISTED)
        return cards[0] if cards else b""

    def _left(self, one: Selection) -> bool:
        """Whether the filtered list held the Task that left the Board, archived or ended, found without the filters
        leaving it unmeets."""
        kept = [group for group in one.terms if all(term.field not in _LEFT for term in group)]
        gone = [Term("archived", "=", True), Term("ended", "=", True)]
        return bool(self._feed.summary_count(replace(one, archived=None, terms=[*kept, gone])))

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
