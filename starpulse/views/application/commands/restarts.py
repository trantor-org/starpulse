"""`POST /api/v1/tasks/{id}:restart` hands the restart of a held task's session to the task actor, which holds a busy
session's until it is idle, checkpoints it, stops it and resumes it under its own id."""

import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import HolderNotRunning, HolderRestarting, NoHolder, NoSessionService
from starpulse.contracts.api.dto.requests import TaskRestartRequest
from starpulse.sessions.ports.harness import SessionRestarts
from starpulse.views.application.commands.guard import held_task, not_held, with_request

_RESTARTING: set[str] = set()  # the holders a restart is being asked of now
_RESTARTING_LOCK = threading.Lock()


@contextmanager
def _restarting(task: str, holder: str) -> Generator[None]:
    with _RESTARTING_LOCK:
        if holder in _RESTARTING:
            raise HolderRestarting(task=task, session=holder).refused()
        _RESTARTING.add(holder)
    try:
        yield
    finally:
        with _RESTARTING_LOCK:
            _RESTARTING.discard(holder)


def _held(task: str, feed: BoardFeed) -> tuple[Mapping[str, Any], str]:
    """The open task `task` and the session holding it; raises its refusal."""
    if (task_row := held_task(feed, task)) is None:
        raise not_held(feed, task)
    if not (holder := str(task_row.get("assignee") or "")):
        raise NoHolder(task=task).refused()
    return task_row, holder


@with_request(TaskRestartRequest, "Restarting a task's session")
def ask_restart(
    _request: TaskRestartRequest,
    task: str,
    feed: BoardFeed,
    sessions: SessionRestarts | None,
    ask: Callable[[str, str], bool] | None,
    asked: Callable[[str], str | None] | None,
) -> None:
    restart_holder(task, feed, sessions, ask, asked)


def restart_holder(
    task: str,
    feed: BoardFeed,
    sessions: SessionRestarts | None,
    ask: Callable[[str, str], bool] | None,
    asked: Callable[[str], str | None] | None,
    keep: Callable[[bool], None] = lambda _: None,
    expected: str | None = None,
) -> None:
    """Hand the task actor the restart of the session holding `task`: a 409 when no session holds it, its holder is no
    longer the `expected` one a caller judged, none is running under it, or a restart of it is already asked. A busy
    session is taken: the actor restarts it once it settles idle. The request reads whether the session is running, and
    writes, stops and resumes nothing.

    `keep(True)` records what the restart applies, once nothing but the ask itself can refuse it and before the actor can
    act on it; `keep(False)` drops it when the ask is refused."""
    if sessions is None or ask is None or asked is None:
        raise NoSessionService().refused()
    _, holder = _held(task, feed)
    if expected is not None and holder != expected:
        raise NoHolder(task=task).refused()
    with _restarting(task, holder):  # held until the ask is recorded, so two sends record one
        if asked(holder):
            raise HolderRestarting(task=task, session=holder).refused()
        if sessions.running(holder, feed.continuation(task)) is None:
            raise HolderNotRunning(task=task, session=holder).refused()
        keep(True)
        if not ask(holder, task):
            keep(False)
            raise HolderRestarting(task=task, session=holder).refused()
