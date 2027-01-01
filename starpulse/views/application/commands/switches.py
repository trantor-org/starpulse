"""`POST /api/v1/tasks/{id}:switchAccount` hands the task actor the move of a held task to a session on another
account. The old session is marked switched away before the new one starts, so the task never has two sessions that take
a turn."""

from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import NoHolder, NoTaskActor, Refusal, SwitchRefused, SwitchUnconfirmed
from starpulse.contracts.api.dto.v1.tasks import TaskSwitchRequestV1
from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.event_log.asks import start_intents
from starpulse.event_log.sessions import switched
from starpulse.event_log.state.bucket import Bucket
from starpulse.views.application.commands.guard import held_task, not_held, with_request
from starpulse.views.application.commands.moves import Dispatcher, dispatch_task, lane_refusal

#: The session row of the holder: its harness, account and terminal, or None for one no adapter opened.
Opened = Callable[[str], tuple[str, str, str] | None]


def answer_switch(
    ask: Mapping[str, Any],
    *,
    feed: BoardFeed,
    dispatch: Dispatcher | None,
    started: Callable[[str], bool],
    start: Callable[..., str],
    opened: Opened,
    restore: Callable[[str, str], None],
    close: Callable[[], None],
    state: Bucket,
    pin: Callable[[str, str], str],
) -> tuple[str, str, dict[str, Any]]:
    """The answer to the switch `ask` (a `start-requested` entry's fields), published as an adoption or a refusal is.

    The new session starts on the account `ask` names, else on the one the pick chooses, never on the old one's, and the
    dispatch that replaces the holder is its adoption, which `pin` makes at once, answering why it did not. `close` then
    closes the old session where its route answers. A dispatch that does not hold leaves the task with the old session,
    whose row `restore` makes the live one again, and closes the new one instead. No session starts for a task whose
    lane takes no dispatch.

    An `ask` with a `start` (the settings of a `:start` naming another harness) moves the task to a `Resume` session on
    that harness instead, on the account the pick chooses. Its `bound`, when the board does not show the session bound
    to the task as the holder, is that session: it is the old one, and the dispatch still replaces the holder shown,
    which no longer runs.
    """
    task, holder = str(ask["task"]), str(ask["holder"])
    old_session = str(ask.get("bound") or holder)
    stale = holder if holder not in ("", old_session) else ""
    answered = {"request": ask["request"]}

    def refused(why: str) -> tuple[str, str, dict[str, Any]]:
        return start_intents.REFUSED, task, {**answered, "error": why}

    task_row = held_task(feed, task, lean=True)
    if task_row is None or str(task_row.get("assignee") or "") != holder:
        return refused(f"{task} is no longer held by {holder}")
    if frozen := task_row.get("frozen"):
        return refused(f"{task} is frozen by {frozen['by']}: {frozen['reason']}")
    rebind = feed.roles.rebinds(task_row["state"])
    if barred := lane_refusal(feed, task, task_row, rebind):
        return refused(barred.model.error)
    if (old := opened(old_session)) is None:
        return refused(f"StarPulse opened {task}'s session through no account's adapter, so it cannot close it")
    harness, account, terminal = old
    opening: dict[str, Any]
    if moved := ask.get("start"):  # beside: the old session's terminal holds the task's name until it is closed
        opening = {**moved, "verb": "Resume", "beside": True}
    else:
        opening = {"harness": harness, "verb": "Resume", "leaving": account, "to": ask.get("account")}
    switched.mark(state, old_session, task, harness, account, terminal)
    session = ""
    try:
        session = start(task, **opening)
    except StartFailedError as error:
        return refused(str(error))
    finally:
        if not session:  # nothing replaces the old session, so it keeps the task and its turns
            switched.unmark(state, old_session)
    switched.replaced(state, old_session)
    if dispatch is not None:  # named: the new session is bound by the id it was started under
        dispatch = partial(dispatch, started_on=opening["harness"], named=True)
    try:
        if stale:  # gone to the actor while it pins, whatever a terminal shared with the old session answers
            switched.mark(state, stale, task, harness, "", "")
            switched.replaced(state, stale)
        dispatch_task(task, session, holder, feed, dispatch, started(task), rebind=rebind)
        why = pin(task, session)
    except Refusal as error:
        why = error.model.error
    finally:
        if stale:
            switched.unmark(state, stale)
    if why:
        switched.unmark(state, old_session)
        restore(task, old_session)
        # the new session is the one to close; one no adapter opened is only given no turn
        switched.mark(state, session, task, *(opened(session) or (opening["harness"], "", "")))
        switched.replaced(state, session)
        switched.adopted(state, session)
    else:
        switched.adopted(state, old_session)
    close()
    return refused(why) if why else (start_intents.ADOPTED, task, {**answered, "session": session})


@with_request(TaskSwitchRequestV1, "Switching a task's account")
def switch_account(
    request: TaskSwitchRequestV1,
    task: str,
    feed: BoardFeed,
    ask: Callable[[Mapping[str, Any]], tuple[str, dict[str, Any]] | None] | None,
    rows: Callable[[str], list[dict[str, Any]]] | None,
) -> dict[str, Any]:
    """Hand the task actor the switch of `task`, and return the new session's row."""
    if ask is None or rows is None:
        raise NoTaskActor().refused()
    if (task_row := held_task(feed, task)) is None:
        raise not_held(feed, task)
    if not (holder := str(task_row.get("assignee") or "")):
        raise NoHolder(task=task).refused()
    named = {"account": request.account} if request.account else {}
    if (answer := ask({"task": task, "switch": True, "holder": holder, **named})) is None:
        raise SwitchUnconfirmed(task=task).refused()
    made, told = answer
    if made == start_intents.REFUSED:
        raise SwitchRefused(why=told["error"]).refused()
    if (row := next((row for row in rows(task) if row["session"] == told["session"]), None)) is None:
        raise SwitchUnconfirmed(task=task).refused()
    return row
