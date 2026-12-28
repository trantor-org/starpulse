"""Cursor Agent's notify capability: no inbox socket exists, so every event resumes the session, on its account's machine.

Cursor Agent opens no messaging socket a notifier could post to (unlike Claude Code), so this adapter's only path is
the one Claude Code's own notifier falls back to: run a resume command with the event text as the session's next
turn. The grace window keeps a burst of events (several pull-request comments while the session was away) from
resuming the same session more than once.
"""

import logging
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import PurePosixPath

from starpulse.sessions.ports.multiplexer import SessionReach
from starpulse.sessions.ports.notify import Line, Registration

logger = logging.getLogger(__name__)

#: Seconds after a resume during which the session counts as starting and is not resumed again.
RESUME_GRACE_S = 120.0
_RESUME_TIMEOUT_S = 120.0


def resume_with(
    command: Sequence[str], env_of: Callable[[str], Mapping[str, str]] = lambda session: {}
) -> Callable[[Registration, str], bool]:
    """Resume by running ``command`` with the session id and the prompt appended, in the session's directory, on top of
    this process's environment what ``env_of`` names for the session; ``{why}`` in an element reads ``event``, as a
    restart never resumes a Cursor session."""

    def resume(registration: Registration, prompt: str) -> bool:
        try:
            done = subprocess.run(  # fixed argv, no shell
                [*(part.replace("{why}", "event") for part in command), "--resume", registration.session, prompt],
                cwd=registration.cwd or None,
                env={**os.environ, **env_of(registration.session)},
                capture_output=True,
                timeout=_RESUME_TIMEOUT_S,
                check=False,
            )
        except OSError, subprocess.TimeoutExpired:
            return False
        return done.returncode == 0

    return resume


def resume_through(
    routes: SessionReach, local: Callable[[Registration, str], bool]
) -> Callable[[Registration, str], bool]:
    """`local`, but a session on an account's machine is resumed there, as `routes` starts it; `MultiplexerError` when
    that route is down or the session's name is still running."""

    def resume(registration: Registration, prompt: str) -> bool:
        session = registration.session
        if not routes.of(session):
            return local(registration, prompt)
        command = ["cursor-agent", "--resume", session, "--force", prompt]
        return routes.start(session, command, PurePosixPath(registration.cwd))

    return resume


def end_with(command: Sequence[str]) -> Callable[[str, str], bool] | None:
    """End a task's sessions by running ``command`` with ``{task}`` replaced by the task id and ``{lane}`` by the lane
    the task entered, empty when the caller names none; ``None`` when ``command`` is empty."""
    if not command:
        return None

    def end(task: str, lane: str = "") -> bool:
        argv = [part.replace("{task}", task).replace("{lane}", lane) for part in command]
        try:
            done = subprocess.run(argv, capture_output=True, timeout=_RESUME_TIMEOUT_S, check=False)  # no shell
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("cursor: ending %s failed: %s", task, exc)
            return False
        if done.returncode:
            logger.warning("cursor: ending %s exited %d", task, done.returncode)
        return not done.returncode

    return end


class CursorAgentNotifier:
    def __init__(
        self,
        *,
        resume: Callable[[Registration, str], bool],
        now: Callable[[], float],
        delivered: Callable[[str, Sequence[Line]], None] = lambda session, lines: None,
    ) -> None:
        self._resume, self._now, self._delivered = resume, now, delivered
        self._resumed: dict[str, float] = {}

    def notify(self, registration: Registration, lines: Sequence[Line]) -> bool:
        """Whether the events reached the session via a resume; only the newest event of each subject is sent."""
        lines = list({line.subject: line for line in lines}.values())
        now = self._now()
        last = self._resumed.get(registration.session)
        if last is not None and now - last < RESUME_GRACE_S:
            return False
        if not self._resume(registration, "\n".join(line.text for line in lines)):
            return False
        self._resumed[registration.session] = now
        self._delivered(registration.session, lines)
        return True
