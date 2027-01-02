"""`POST /api/v1/sessions/{id}:changeProfile` keeps the pair a holding session is to run on and hands its restart to the
task actor, which resumes it on that pair."""

from collections.abc import Callable
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import NoHolder, NoSessionService, NotHere, Unprocessable
from starpulse.contracts.api.dto.requests import SessionChangeProfileRequest
from starpulse.event_log.asks.start_requests import Profile
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.harness.model.harnesses import Harnesses, concrete
from starpulse.sessions.ports.harness import SessionRestarts
from starpulse.sessions.profile import Default
from starpulse.views.application.commands.guard import with_request
from starpulse.views.application.commands.restarts import restart_holder

__all__ = ["change_profile"]


@with_request(SessionChangeProfileRequest, "Changing a session's model or effort")
def change_profile(
    request: SessionChangeProfileRequest,
    ref: str,
    feed: BoardFeed,
    rows: Callable[[str | None], list[dict[str, Any]]] | None,
    harnesses: Harnesses | None,
    sessions: SessionRestarts | None,
    restart: Callable[[str, str], bool] | None,
    restart_asked: Callable[[str], str | None] | None,
    keep: Callable[[str, Profile | None], None] | None,
) -> dict[str, Any]:
    """The row of the session `ref` (its record's UUID or its own id), whose restart onto the pair the request names is
    asked: 404 for no such session, 409 for one that holds no task or cannot be restarted, 422 for a pair its harness
    does not offer. The change is recorded as the session is restarted, so a report of the old pair never follows it."""
    if rows is None or keep is None or harnesses is None:
        raise NoSessionService().refused()
    found = session_tasks.task_of_ref(feed.engine, ref)
    listed = rows(found) if found else []
    if (row := next((row for row in listed if ref in (row["id"], row["session"])), None)) is None:
        raise NotHere(noun="session", ref=ref).refused()
    known, task = harnesses.harnesses.get(row["harness"]), row["task"]
    held = feed.task(task["key"], lean=True) if task else None
    # a finished task runs no more: a restart of its session would stop it for good
    running = task and held and held["assignee"] in (row["session"], row["runs"])
    if not running or feed.finished([task["key"]]):
        raise NoHolder(task=task["key"] if task else "").refused()
    default = Default(*feed.default_profile(task["key"]))
    was = known.logical(row["model"], row["effort"]) if known and row["model"] else None
    tier = request.model or (was[0] if was else default.model)
    effort = request.effort or (was[1] if was else default.effort)
    runs = harnesses.runs_on(row["harness"], tier, effort)
    runs = runs or (None if request.effort else harnesses.runs_on(row["harness"], tier, None))
    if runs is None:
        raise Unprocessable(error=f"{row['harness']} offers no {tier} at {effort}").refused()
    holder = held["assignee"]
    wanted = Profile(row["id"], row["harness"], *concrete(*runs), request.reason or "unspecified", holder)
    restart_holder(
        task["key"],
        feed,
        sessions,
        restart,
        restart_asked,
        lambda kept: keep(task["key"], wanted if kept else None),
        expected=holder,
    )
    return row
