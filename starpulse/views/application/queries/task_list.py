"""`GET /api/tasks`: the query string as a selection of Tasks, and its page, its count or one change to it."""

import base64
from collections.abc import Callable
from dataclasses import replace

from pydantic_core import from_json, to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.feed.summaries import Phase
from starpulse.contracts.api.dto.errors import BadCursor, BadPull
from starpulse.contracts.api.dto.requests import TaskListRequest
from starpulse.contracts.api.dto.task_list import TaskCount
from starpulse.contracts.pull_urls import cited_pull
from starpulse.contracts.stamps import iso
from starpulse.event_log.readmodel.hot_sql import Selection
from starpulse.machine_engine.model.transitions import Table
from starpulse.sessions.identity import assignees_naming


def task_list(
    asked: TaskListRequest,
    feed: BoardFeed,
    now: float,
    position: Callable[[], int],
    rows: Callable[[int], None],
    phase: Phase,
) -> bytes | TaskCount:
    """The page of Tasks `asked` for as its JSON bytes, holding the stream `position` it was read at, or with `limit=0`
    their count; `rows` is told how many Tasks the page holds and `phase` runs each step of the read by name
    (`selection`, `page`, `held_fields`, `encode`). 422 for a pull or cursor the list does not take."""
    with phase("selection"):
        selection = selection_of(asked, feed, now)
        # before the holders and rows are read: a change after it is replayed, none is missed. A count has none.
        at = position() if asked.limit else 0
        selection = _held(selection, asked, feed)
    if not asked.limit:
        return TaskCount(total=feed.summary_count(selection))
    after = _after(asked.cursor)
    items, following = feed.summary_rows(selection, asked.limit, after, phase=phase)
    rows(len(items))
    with phase("encode"):
        return b'{"items":[%s],"next":%s,"position":%d}' % (b",".join(items), to_json(_cursor(following)), at)


class TaskChanges:
    """What a stream of `asked`'s Tasks sends for each change of the Board. A subclass that reads another filter or draws
    another card overrides the steps that differ."""

    def __init__(
        self,
        asked: TaskListRequest,
        feed: BoardFeed,
        clock: Callable[[], float],
    ) -> None:
        self._asked, self._feed, self._clock = asked, feed, clock
        self._narrowed = bool(asked.model_dump(exclude={"from_", "limit", "cursor"}, exclude_none=True))
        self._selection()  # a filter the list refuses is refused before the stream opens

    def change(self, position: int, kind: str, data: dict) -> bytes | None:
        """The `TaskChange` at `position` as JSON, or None when the change is none of a Task the list holds."""
        if kind not in ("task", "move"):
            return None
        task = data["id"]
        selection = self._selection()
        if selection.ids is not None and task not in selection.ids:
            return None
        # naming ids reaches archived Tasks too, which the list asked for holds only when it names them itself
        narrowed = (selection.archived, selection.completed, selection.shelved, selection.ids)
        live = all(each is None for each in narrowed) and not selection.reaches_archived
        one = replace(selection, ids=[task], archived=False if live else selection.archived)
        held = self._matched(one)
        if kind == "move":
            if not self._feed.summary_count(held):
                return None
            return self._change(position, task, self._event(task, data), b"null")
        card = self._card(held)
        if not card and self._narrowed and not (data["agent"] is None and self._left(one)):
            return None
        return self._change(position, task, b"null", card or b"null")

    def _selection(self) -> Selection:
        return selection_of(self._asked, self._feed, self._clock())

    def _matched(self, selection: Selection) -> Selection:
        return _held(selection, self._asked, self._feed)

    def _card(self, held: Selection) -> bytes:
        return self._feed.summaries(held, 1)[0][1:-1]  # the one row of the array, empty when it holds none

    def _gone(self, one: Selection) -> Selection:
        """`one` as it finds a Task that left the Board: without the state and pull request filters, as archiving moves
        the Task's state and drops its link from them."""
        return replace(one, archived=True, states=None, pull=None)

    def _left(self, one: Selection) -> bool:
        """Whether the filtered list held the Task that left the Board."""
        return bool(self._feed.summary_count(self._matched(self._gone(one))))

    def _change(self, position: int, task: str, event: bytes, card: bytes) -> bytes:
        return _change(position, task, event, card)

    def _event(self, task: str, data: dict) -> bytes:
        return to_json({"task": task} | self._moved(data))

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


def _held(selection: Selection, asked: TaskListRequest, feed: BoardFeed) -> Selection:
    # Only its own Tasks' holders are matched: each costs a read of that session's files, and the Board keeps every
    # holder it ever had.
    if asked.assignee is None:
        return selection
    return replace(selection, holders=assignees_naming(feed.assignees(selection), asked.assignee))


def pull_ref(feed: BoardFeed, named: str) -> str | None:
    """The link reference of the pull request `named` names, None when it names none."""
    found = cited_pull(feed.changes, named)
    return f"change:github:{found.repo}:{found.number}" if found else None


def selection_of(asked: TaskListRequest, feed: BoardFeed, now: float) -> Selection:
    """Every filter of `asked` but `assignee`, which `_held` adds once the rest of the selection is settled."""
    pull = None
    if asked.pull is not None and not (pull := pull_ref(feed, asked.pull)):
        raise BadPull(pull=asked.pull).refused()
    return Selection(
        ids=None if asked.ids is None else asked.ids.split(","),
        states=None if asked.state is None else [feed.roles.keyed(state) for state in asked.state.split(",")],
        label=asked.label,
        milestone=asked.milestone,
        source=asked.source,
        q=asked.q,
        pull=pull,
        archived=asked.archived,
        completed=None if asked.completeTime is None else asked.completeTime.timestamp(),
        shelved=None if asked.archiveTime is None else asked.archiveTime.timestamp(),
    )


def _cursor(following: tuple[float, str] | None) -> str | None:
    return None if following is None else base64.urlsafe_b64encode(to_json(following)).decode()


def _after(cursor: str | None) -> tuple[float, str] | None:
    if cursor is None:
        return None
    try:
        at, task = from_json(base64.urlsafe_b64decode(cursor))
        return float(at), str(task)
    except (ValueError, TypeError) as exc:
        raise BadCursor(cursor=cursor).refused() from exc
