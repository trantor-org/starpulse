"""`POST /api/tasks/{id}/restart`: checkpoint a held task, stop its idle session and resume it under its own id.

Nothing writes the holder: the resumed process declares the id the task already holds, and the task actor keeps the
lease through the stop the checkpoint comment announces.
"""

import threading
import uuid
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import refusal
from starpulse.contracts.api.dto.requests import TaskRestartRequest
from starpulse.contracts.api.dto.results import Restarted
from starpulse.contracts.operator_ask import AUTOMATED_NOTICE, RESTART_CHECKPOINT
from starpulse.sessions.ports.session import SessionRefused
from starpulse.views.application.commands.guard import held_task, not_held, with_request
from starpulse.views.ports.services import SessionRestarts

_REVIEW_REFUSED = "Review refused:"
_RESTARTING: set[str] = set()  # the holders a restart is stopping or resuming now
_RESTARTING_LOCK = threading.Lock()


@contextmanager
def _restarting(task: str, holder: str) -> Generator[None]:
    with _RESTARTING_LOCK:
        if holder in _RESTARTING:
            raise refusal(409, {"error": f"{task}: session {holder} is already being restarted"})
        _RESTARTING.add(holder)
    try:
        yield
    finally:
        with _RESTARTING_LOCK:
            _RESTARTING.discard(holder)


def _checkpoint_text(checkpoint: str, state: str, record: Mapping[str, Any]) -> str:
    criteria = list(enumerate(record.get("acceptanceCriteria") or [], 1))
    done = [f"#{n} {c['text']}" for n, c in criteria if c.get("checked")]
    left = [f"#{n} {c['text']}" for n, c in criteria if not c.get("checked")]
    comments = [comment["text"] for comment in record.get("comments") or []]
    # A refusal that is still the latest comment is the word the resumed session has yet to act on.
    refusal = comments[-1] if comments and comments[-1].startswith(_REVIEW_REFUSED) else ""
    steps = ["rework per the refusal above", *left] if refusal else left or ["all criteria checked"]
    pulls = "; ".join(f"#{pull['number']} {pull['state']}" for pull in record.get("pulls") or [])
    return "\n".join(
        [
            f"{RESTART_CHECKPOINT}{checkpoint}",
            f"state: {state}",
            f"pull requests: {pulls or 'none'}",
            "done: " + ("; ".join(done) or "no criterion checked yet"),
            *([f"unanswered: {refusal}"] if refusal else []),
            "next: " + "; ".join(steps),
            "The session is stopped and resumed under the same session id; this comment is its handover.",
        ]
    )


@with_request(TaskRestartRequest, "Restarting a task's session")
def restart_task(
    _request: TaskRestartRequest,
    task: str,
    feed: BoardFeed,
    sessions: SessionRestarts | None,
    record: Callable[[], Mapping[str, Any]],
    comment: Callable[[str, str], None],
) -> Restarted:
    """Restart the session holding `task`, `record` reading the task whole and `comment` writing as a holder.

    A 409 before anything is written when no session holds the task, none is running under its holder, the one that
    is cannot be cut off now, or a restart of that holder is already under way; a 502 after the checkpoint when it does not stop or does not resume.
    """
    if sessions is None:
        raise refusal(409, {"error": "this server starts and resumes no session (start_sessions = false)"})
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    if not (holder := str(agent.get("assignee") or "")):
        raise refusal(409, {"error": f"{task}: no session holds it"})
    with _restarting(task, holder):
        return _restart(task, holder, agent, sessions, record, comment)


def _restart(
    task: str,
    holder: str,
    agent: Mapping[str, Any],
    sessions: SessionRestarts,
    record: Callable[[], Mapping[str, Any]],
    comment: Callable[[str, str], None],
) -> Restarted:
    if (running := sessions.running(holder)) is None:
        raise refusal(409, {"error": f"{task}: session {holder} is not running; start {task} resumes it"})
    if running.busy:
        raise refusal(409, {"error": f"{task}: session {holder} is not idle: {running.busy}"})
    checkpoint = f"ckpt-{uuid.uuid4().hex[:8]}"
    comment(holder, _checkpoint_text(checkpoint, agent["state"], record()))
    try:
        sessions.stop(running)
    except SessionRefused as exc:
        raise refusal(502, {"error": f"{task}: session {running.session} did not stop: {exc}"}) from exc
    prompt = (
        f"{AUTOMATED_NOTICE} Restarted. Read the task comment `{checkpoint}` on {task} "
        f"(`board_query` of {task}), then continue from its next line."
    )
    if not sessions.resume(running, prompt):
        raise refusal(502, {"error": f"{task}: session {running.session} stopped but did not resume"})
    return Restarted(task=task, session=running.session, checkpoint=checkpoint, cwd=running.cwd)
