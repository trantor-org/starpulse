"""`POST /api/tasks/{id}/restart`: checkpoint a held task, stop its idle session and resume it under its own id.
`POST /api/v1/tasks/{id}:restart` hands the restart to the task actor, which holds a busy session's until it is idle.

Nothing writes the holder: the resumed process declares the id the task already holds, and the task actor keeps the
lease through the stop of a restart it reads as kept (`start_requests.keep_checkpoint`). The checkpoint comment is the
resumed session's handover, read by no program.
"""

import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import (
    HolderBusy,
    HolderNotRunning,
    HolderRestarting,
    NoHolder,
    NoSessionService,
    SessionNotResumed,
    SessionNotStopped,
)
from starpulse.contracts.api.dto.requests import TaskRestartRequest
from starpulse.contracts.api.dto.results import Restarted
from starpulse.contracts.refusals import Refusal
from starpulse.sessions.checkpoint import checkpoint_comment, resume_prompt
from starpulse.sessions.ports.harness import RunningSession, SessionRestarts
from starpulse.sessions.ports.session import SessionRefused
from starpulse.views.application.commands.guard import held_task, not_held, with_request

_RESTARTING: set[str] = set()  # the holders a restart is stopping or resuming now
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
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    if not (holder := str(agent.get("assignee") or "")):
        raise NoHolder(task=task).refused()
    return agent, holder


def _running(task: str, holder: str, sessions: SessionRestarts, feed: BoardFeed) -> RunningSession:
    """The running session of `holder`'s conversation; raises its refusal."""
    if (running := sessions.running(holder, feed.continuation(task))) is None:
        raise HolderNotRunning(task=task, session=holder).refused()
    return running


def _idle(task: str, holder: str, sessions: SessionRestarts, feed: BoardFeed) -> RunningSession:
    """The running session of `holder`'s conversation, which can be cut off now; raises its refusal."""
    if (running := _running(task, holder, sessions, feed)).busy:
        raise HolderBusy(task=task, session=holder, busy=running.busy).refused()
    return running


@with_request(TaskRestartRequest, "Restarting a task's session")
def restart_task(
    _request: TaskRestartRequest,
    task: str,
    feed: BoardFeed,
    sessions: SessionRestarts | None,
    asked: Callable[[str], str | None] | None,
    record: Callable[[], Mapping[str, Any]],
    comment: Callable[[str, str], None],
    keep: Callable[[str, str | None], None] | None,
) -> Restarted:
    """Restart the session holding `task`, `record` reading the task whole, `comment` writing as a holder and `keep`
    telling the task actor, when there is one, of the restart before its stop.

    A 409 before anything is written when no session holds the task, none is running under its holder, the one that
    is cannot be cut off now, or a restart of that holder is already under way or `asked` of the task actor. After the
    checkpoint: a 409, said in a second comment, when the session ended or turned busy since; a 502 when it does not
    stop or does not resume.
    """
    if sessions is None:
        raise NoSessionService().refused()
    agent, holder = _held(task, feed)
    with _restarting(task, holder):
        if asked is not None and asked(holder):
            raise HolderRestarting(task=task, session=holder).refused()
        running = _idle(task, holder, sessions, feed)
        checkpoint, text = checkpoint_comment(agent["state"], record())
        comment(holder, text)
        try:
            # it may have turned busy or ended while the checkpoint was written
            running = _idle(task, holder, sessions, feed)
        except Refusal as refusal:
            comment(holder, f"Not restarted: {refusal.model.error}")
            raise
        if keep:
            keep(agent["id"], checkpoint)
        stopped = False
        try:
            sessions.stop(running)
            stopped = True
        except SessionRefused as exc:
            raise SessionNotStopped(task=task, session=running.session, reason=str(exc)).refused() from exc
        finally:
            if keep and not stopped:
                keep(agent["id"], None)
        if not sessions.resume(running, resume_prompt(task, checkpoint)):
            raise SessionNotResumed(task=task, session=running.session).refused()
    return Restarted(task=task, session=running.session, checkpoint=checkpoint, cwd=running.cwd)


@with_request(TaskRestartRequest, "Restarting a task's session")
def ask_restart(
    _request: TaskRestartRequest,
    task: str,
    feed: BoardFeed,
    sessions: SessionRestarts | None,
    ask: Callable[[str, str], bool] | None,
    asked: Callable[[str], str | None] | None,
) -> None:
    """Hand the task actor the restart of the session holding `task`, refused as `restart_task` refuses it, save that a
    busy session is taken: the actor restarts it once it settles idle. The request reads whether the session is
    running, and writes, stops and resumes nothing."""
    if sessions is None or ask is None or asked is None:
        raise NoSessionService().refused()
    _, holder = _held(task, feed)
    with _restarting(task, holder):  # held until the ask is recorded, so the older route cannot start between
        if asked(holder):
            raise HolderRestarting(task=task, session=holder).refused()
        _running(task, holder, sessions, feed)
        if not ask(holder, task):
            raise HolderRestarting(task=task, session=holder).refused()
