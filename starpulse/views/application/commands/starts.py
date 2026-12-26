"""The answer to a start intent: whether the session a hand-started `agent-cmd start` names holds its task."""

from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import NoTaskActor, Refusal, TakeRefused, TakeUnconfirmed
from starpulse.contracts.api.dto.v1_tasks import TaskTakeRequestV1
from starpulse.event_log import start_intents
from starpulse.views.application.commands.guard import held_task, with_request
from starpulse.views.application.commands.moves import Dispatcher, Entrypoint, Live, dispatch_task


def answer_start(
    ask: Mapping[str, Any],
    feed: BoardFeed,
    dispatch: Dispatcher | None,
    started: Callable[[str], bool],
    live: Live | None,
    entrypoint: Entrypoint | None = None,
    row_of: Callable[[str], str | None] = lambda _session: None,
) -> tuple[str, str, dict[str, Any]]:
    """The answer to the start intent `ask` (a `start-requested` entry's fields): the event it is published as, the task
    it is published under and its data, naming the `request`.

    The session is adopted by the dispatch this publishes, under the refusals `dispatch_task` gives: a session its harness
    cannot confirm live, a frozen task or one outside the startable lanes, and a task another live session holds. A
    holder the harness no longer confirms is the dispatch's `replaces`, so a session ended before this one started
    gives way to it.

    A `take` is the session's own report of itself, so no harness is asked whether it or the holder runs: a task that
    names a holder refuses it until that session's end clears it. It is bound under the id, `harness` and `account` it
    names. A session keeps the row of its first task (`row_of`), so its take of another is refused.
    """
    task, session = str(ask["task"]), str(ask["session"])
    answered = {"request": ask["request"], "session": session}
    if ask.get("take"):
        live = None
        if (kept := row_of(session)) and kept != task:
            why = f"session {session} has its row on {kept} and keeps it: take {task} from a new session"
            return start_intents.REFUSED, task, {**answered, "error": why}
        if dispatch is not None:
            dispatch = partial(dispatch, started_on=ask.get("harness") or "", account=ask.get("account"), named=True)
    task_row = held_task(feed, task)
    holder = str((task_row or {}).get("assignee") or "")
    replaces = holder if holder and live is not None and not live(holder) else ""
    try:
        dispatch_task(task, session, replaces, feed, dispatch, started(task), entrypoint, live)
    except Refusal as refused:
        return start_intents.REFUSED, task, {**answered, "error": refused.model.error}
    return start_intents.ADOPTED, task, answered


@with_request(TaskTakeRequestV1, "Taking a task")
def take_task(
    request: TaskTakeRequestV1,
    task: str,
    ask: Callable[[Mapping[str, Any]], tuple[str, dict[str, Any]] | None] | None,
    rows: Callable[[str], list[dict[str, Any]]] | None,
) -> dict[str, Any]:
    """Hand the task actor the take of `task` by the session `request` names, and return the session's row of it."""
    if ask is None or rows is None:
        raise NoTaskActor().refused()
    named = request.model_dump(exclude={"requestId"}, exclude_none=True)
    if (answer := ask({"task": task, "take": True, **named})) is None:
        raise TakeUnconfirmed(task=task).refused()
    made, told = answer
    if made == start_intents.REFUSED:
        raise TakeRefused(why=told["error"]).refused()
    # none when the actor adopted the session but its row was not bound: asking again binds it
    if (row := next((row for row in rows(task) if row["session"] == request.session), None)) is None:
        raise TakeUnconfirmed(task=task).refused()
    return row
