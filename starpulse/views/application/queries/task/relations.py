"""`GET /api/v1/taskRelations`: a page of how Tasks wait on and follow each other, as the `filter` narrows it."""

from collections.abc import Callable

from pydantic import TypeAdapter
from pydantic_core import to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.v1.tasks import TaskRelationListRequestV1
from starpulse.contracts.tasks.source import TaskSource
from starpulse.views.application.queries.list_filter import list_filter
from starpulse.views.application.queries.page_tokens import page_place, page_token
from starpulse.views.application.queries.record_reads_v1 import size_of

#: The most relations one page answers.
MAX_RELATIONS = 1000
#: A `pageToken`'s parts: the task key, wait number, related key and type the page ended on, and its filter.
_TOKEN = TypeAdapter(tuple[str, int, str, str, str])


def task_relations(asked: TaskRelationListRequestV1, feed: BoardFeed, position: Callable[[], int]) -> bytes:
    """The page `asked` for, as its JSON bytes."""
    groups = list_filter("taskRelations", asked.filter)
    after = page_place(asked.pageToken, asked.filter, _TOKEN)[:4] if asked.pageToken else None
    at = position()  # before the rows are read: a change after it is replayed, none is missed
    size = size_of(MAX_RELATIONS, asked.pageSize)
    with feed.pinned_rows():
        found = feed.relations(groups, after, size + 1)
        page = found[:size]
        following = ""
        if len(found) > size:
            last = page[-1]
            following = page_token((last["taskKey"], last["n"], last["relatedTaskKey"], last["type"]), asked.filter)
        # a first page with none following holds every match: a count would be one more statement for the same number
        total = len(page) if after is None and not following else feed.relation_count(groups)
    for row in page:
        del row["n"]  # its place in the order, which the answer's rows state by their own
        row["done"] = None if row["done"] is None else bool(row["done"])
        row["source"] = TaskSource.read(row["source"])
    return to_json({"taskRelations": page, "nextPageToken": following, "totalSize": total, "position": at})
