"""`GET /api/v1/kanban`: what the Kanban's first cards show, read in one answer."""

from collections.abc import Callable
from datetime import UTC, datetime

from pydantic_core import to_json

from starpulse.board.model import declared_views
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.feed.summaries import KANBAN_ARCHIVED, KANBAN_TASK
from starpulse.event_log.readmodel.hot_sql import Selection
from starpulse.views.application.queries.task_filter import filtered
from starpulse.views.model.machine_shape import BOARD

#: How far back a done task is still shown or counted.
_FINISHED_FOR_S = 86_400.0
#: Past any board's size, so the cards are read in one page.
_EVERY = 1_000_000


def kanban(
    feed: BoardFeed,
    position: Callable[[], int],
    now: float,
    task_prefix: str,
    machine: Callable[[], bytes],
) -> bytes:
    """A `KanbanV1`, encoded as it is read; `machine` answers its `machine`."""
    at = position()  # before the reads: a change after it is replayed, none is missed
    view = declared_views.served(feed.machines[BOARD].get("views", {})).get("kanban")
    kept = view["list"].get("filter") if view else None

    def selected(*terms: str) -> Selection:
        return filtered(" AND ".join(filter(None, (kept, *terms))), feed)

    def cards(selection: Selection) -> bytes:
        return b",".join(feed.summary_rows(selection, _EVERY, shape=KANBAN_TASK)[0])

    open_tasks = selected("ended = false")
    with feed.pinned_rows():
        milestones = feed.milestone_keys(open_tasks)
        finished = archived = b""
        if done := feed.roles.done:
            since = datetime.fromtimestamp(now - _FINISHED_FOR_S, UTC).isoformat()
            finished_today = (f'completedOn >= "{since}"', f'state = "{done}"')
            on_board = selected(*finished_today, "archived = false")
            off_board = selected(*finished_today, "archived = true")
            milestones |= feed.milestone_keys(selected(*finished_today))  # archived or not, in one query
            finished, archived = cards(on_board), feed.bare_tasks(off_board, KANBAN_ARCHIVED)
        return (
            b'{"position":%d,"taskPrefix":%s,"roles":%s,"view":%s,"machine":%s,"tasks":[%s],"finishedTasks":[%s],'
            b'"archivedTasks":[%s],"milestones":%s}'
            % (
                at,
                to_json(task_prefix),
                to_json(feed.roles.wire()),
                to_json(view),
                machine(),
                cards(open_tasks),
                finished,
                archived,
                to_json([{"id": id_, "key": key} for id_, key in milestones.items()]),
            )
        )
