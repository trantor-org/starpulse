"""A task's brief as plain text, which the first message of a new session on it carries.

It is the read the `board_task` tool answers, the `FULL` view and the comments worth reading unasked, so the two cannot
disagree.
"""

from typing import Any

from pydantic_core import from_json

from starpulse.agent_tools.serving.openapi_tools import worth_reading
from starpulse.board import NativeBoard
from starpulse.board.model.acceptance import resolved
from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.v1.tasks import CommentListRequestV1
from starpulse.harness.model.harnesses import Harnesses
from starpulse.views.application.queries.record_reads_v1 import list_comments
from starpulse.views.application.queries.task.list_v1 import TaskViews


def task_brief(feed: BoardFeed, board: NativeBoard, harnesses: Harnesses | None, task: str) -> str:
    """The brief of `task`: its title, size and `etag`, description, open criteria, notes and comments."""
    said: list[dict[str, Any]] = []
    with feed.pinned():
        found = from_json(TaskViews(feed, board.read_listed, board.read_full, lambda: harnesses).one(task, "FULL"))
        uuid, token = feed.uuids([task])[task], ""
        while True:
            page = list_comments(CommentListRequestV1(pageToken=token), board, uuid)
            said += page.model_dump(mode="json")["comments"]
            if not (token := page.nextPageToken):
                break
    return _text(found, worth_reading(found, said), len(said))


def _text(task: dict[str, Any], comments: list[dict[str, Any]], said: int) -> str:
    """`task` and the `comments` kept of the `said` on it, each part with nothing to say left out."""
    criteria = [f"{each['n']}. {each['text']}" for each in task["criteria"] if not resolved(each)]
    older = f" ({omitted} older left out: `board_task` with `allComments`)" if (omitted := said - len(comments)) else ""
    parts = [
        f"{task['key']}: {task['title']}\nSize {task['size']}, etag {task['etag']}",
        task["description"],
        "\n".join(["Criteria:", *criteria]) if criteria else "",
        f"Notes:\n{task['notes']}" if task["notes"] else "",
        "\n".join(
            [
                f"Comments{older}:",
                *(f"#{each['n']} {each['actor']}, {each['at']}:\n{each['text']}" for each in comments),
            ]
        )
        if comments
        else "",
    ]
    return "\n\n".join(filter(None, parts))
