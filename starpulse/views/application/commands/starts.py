"""The answer to a start intent: whether the session a hand-started `agent-cmd start` names holds its task."""

from collections.abc import Callable, Mapping
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import Refusal
from starpulse.event_log import start_intents
from starpulse.views.application.commands.guard import held_task
from starpulse.views.application.commands.moves import Dispatcher, Entrypoint, Live, dispatch_task


def answer_start(
    ask: Mapping[str, Any],
    feed: BoardFeed,
    dispatch: Dispatcher | None,
    started: Callable[[str], bool],
    live: Live | None,
    entrypoint: Entrypoint | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """The answer to the start intent `ask` (a `start-requested` entry's fields): the event it is published as, the task
    it is published under and its data, naming the `request`.

    The session is adopted by the dispatch this publishes, under the refusals `dispatch_task` gives: a session its harness
    cannot confirm live, a frozen task or one outside the startable lanes, and a task another live session holds. A
    holder the harness no longer confirms is the dispatch's `replaces`, so a session ended before this one started
    gives way to it.
    """
    task, session = str(ask["task"]), str(ask["session"])
    task_row = held_task(feed, task)
    holder = str((task_row or {}).get("assignee") or "")
    replaces = holder if holder and live is not None and not live(holder) else ""
    try:
        dispatch_task(task, session, replaces, feed, dispatch, started(task), entrypoint, live)
    except Refusal as refused:
        return (
            start_intents.REFUSED,
            task,
            {"request": ask["request"], "session": session, "error": refused.model.error},
        )
    return start_intents.ADOPTED, task, {"request": ask["request"], "session": session}
