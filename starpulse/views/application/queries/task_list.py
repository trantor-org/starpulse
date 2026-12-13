"""`GET /api/tasks`: the query string as a selection of Tasks, and its page or its count."""

import base64

from pydantic_core import from_json, to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import refusal
from starpulse.contracts.api.dto.requests import TaskListRequest
from starpulse.contracts.api.dto.task_list import TaskCount
from starpulse.event_log.readmodel.hot_sql import Selection
from starpulse.github.model.pulls import cited_pull

_DAY = 86400.0


def task_list(asked: TaskListRequest, feed: BoardFeed, now: float) -> bytes | TaskCount:
    """The page of Tasks `asked` for as its JSON bytes, or with `limit=0` their count; 422 for a pull or cursor the
    list does not take."""
    selection = _selection(asked, feed, now)
    if not asked.limit:
        return TaskCount(total=feed.summary_count(selection))
    items, following = feed.summaries(selection, asked.limit, _after(asked.cursor))
    return b'{"items":%s,"next":%s}' % (items.encode(), to_json(_cursor(following)))


def _selection(asked: TaskListRequest, feed: BoardFeed, now: float) -> Selection:
    pull = None
    if asked.pull is not None:
        if not (named := cited_pull(asked.pull)):
            raise refusal(422, {"error": f"pull takes `owner/name#N`, not {asked.pull!r}"})
        pull = f"change:github:{named.repo}:{named.number}"
    return Selection(
        ids=None if asked.ids is None else asked.ids.split(","),
        states=None if asked.state is None else [feed.roles.keyed(state) for state in asked.state.split(",")],
        label=asked.label,
        milestone=asked.milestone,
        assignee=asked.assignee,
        source=asked.source,
        q=asked.q,
        pull=pull,
        archived=asked.archived,
        finished=None if asked.doneWithinDays is None else now - asked.doneWithinDays * _DAY,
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
        raise refusal(422, {"error": f"cursor takes a page's `next`, not {cursor!r}"}) from exc
