"""`GET /api/tasks`: the query string as a selection of Tasks, and its page, its count or one change to it."""

import base64
from collections.abc import Callable
from dataclasses import replace

from pydantic_core import from_json, to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.feed.summaries import Phase, Worked
from starpulse.contracts.api.dto.errors import BadCursor, BadPull
from starpulse.contracts.api.dto.requests import TaskListRequest
from starpulse.contracts.api.dto.task_list import TaskCount
from starpulse.contracts.pull_urls import cited_pull
from starpulse.contracts.stamps import iso
from starpulse.event_log.readmodel.hot_sql import Selection
from starpulse.machine_engine.model.transitions import Table
from starpulse.sessions.identity import assignees_naming

_DAY = 86400.0


def task_list(
    asked: TaskListRequest,
    feed: BoardFeed,
    worked: Worked,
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
    if not asked.limit:
        return TaskCount(total=feed.summary_count(selection))
    after = _after(asked.cursor)
    at = position()  # before the rows: a change after it is replayed, none is missed
    items, following = feed.summary_rows(selection, asked.limit, worked, after, phase=phase)
    rows(len(items))
    with phase("encode"):
        return b'{"items":[%s],"next":%s,"position":%d}' % (",".join(items).encode(), to_json(_cursor(following)), at)


class TaskChanges:
    """What a stream of `asked`'s Tasks sends for each change of the Board."""

    def __init__(
        self,
        asked: TaskListRequest,
        feed: BoardFeed,
        worked: Worked,
        clock: Callable[[], float],
        derived: Callable[[int], bytes] | None = None,
        beside: Callable[[int, str], bytes] | None = None,
    ) -> None:
        self._asked, self._feed, self._worked, self._clock, self._derived = asked, feed, worked, clock, derived
        self._beside = beside  # what every change of a Task carries besides, the Star Map's counts and step
        self._narrowed = bool(asked.model_dump(exclude={"from_", "limit", "cursor", "view"}, exclude_none=True))
        selection_of(asked, feed, clock())  # a filter the list refuses is refused before the stream opens

    def change(self, position: int, kind: str, data: dict) -> bytes | None:
        """The `TaskChange` at `position` as JSON, or None when the change is none of a Task the list holds."""
        if kind not in ("task", "move"):
            return None
        task = data["id"]
        selection = selection_of(self._asked, self._feed, self._clock())
        if selection.ids is not None and task not in selection.ids:
            return None
        # naming ids reaches archived Tasks too, which the list asked for holds only when it names them itself
        narrowed = (selection.archived, selection.finished, selection.completed, selection.shelved, selection.ids)
        live = all(each is None for each in narrowed)
        one = replace(selection, ids=[task], archived=False if live else selection.archived)
        if kind == "move":
            if not self._feed.summary_count(one):
                return None
            return _change(position, task, self._event(task, data), b"null", self._besides(position, task))
        card = self._feed.summaries(one, 1, self._worked)[0][
            1:-1
        ].encode()  # the one row of the array, empty when it holds none
        if not card and self._narrowed and not (data["agent"] is None and self._left(one)):
            return None
        derived = b',"derived":%s' % self._derived(position) if self._derived and not self._narrowed else b""
        return _change(position, task, b"null", card or b"null", derived + self._besides(position, task))

    def _besides(self, position: int, task: str) -> bytes:
        return self._beside(position, task) if self._beside and not self._narrowed else b""

    def _left(self, one: Selection) -> bool:
        """Whether the filtered list held the Task that left the Board: judged without the state and pull request
        filters, as archiving moves the Task's state and drops its link from them."""
        return bool(self._feed.summary_count(replace(one, archived=True, states=None, pull=None)))

    def _event(self, task: str, data: dict) -> bytes:
        machine, trail = data["machine"], data["agent"]["trail"]
        step = trail[-1]
        before = trail[-2]["state"] if len(trail) > 1 else Table(self._feed.machines[machine]).initial
        moved = {"task": task, "machine": machine, "event": step["event"], "from": before}
        if named := step.get("id"):
            moved["id"] = named  # a ci step's names the pull request it moved
        return to_json(moved | {"to": step["state"], "at": iso(step["at"])})


def _change(position: int, task: str, event: bytes, card: bytes, beside: bytes = b"") -> bytes:
    return b'{"position":%d,"id":%s,"event":%s,"card":%s%s}' % (position, to_json(task), event, card, beside)


def selection_of(asked: TaskListRequest, feed: BoardFeed, now: float) -> Selection:
    pull = None
    if asked.pull is not None:
        if not (named := cited_pull(asked.pull)):
            raise BadPull(pull=asked.pull).refused()
        pull = f"change:github:{named.repo}:{named.number}"
    return Selection(
        ids=None if asked.ids is None else asked.ids.split(","),
        states=None if asked.state is None else [feed.roles.keyed(state) for state in asked.state.split(",")],
        label=asked.label,
        milestone=asked.milestone,
        holders=None if asked.assignee is None else assignees_naming(feed.assignees(), asked.assignee),
        source=asked.source,
        q=asked.q,
        pull=pull,
        archived=asked.archived,
        finished=None if asked.doneWithinDays is None else now - asked.doneWithinDays * _DAY,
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
