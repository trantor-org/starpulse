"""Cursor Agent as the configured harness: its transcripts and launch command.

Cursor Agent keeps no per-process registry (unlike Claude Code's ``<sessions>/<pid>.json``): it has no inbox socket,
no entrypoint distinction and no bridge id of its own. Every method here that would need one answers honestly with
``None`` or empty rather than reading a process's ``/proc/<pid>/environ`` to guess at it.
"""

import time
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from starpulse.event_log import cursor_sessions
from starpulse.sessions.adapters.outbound import cursor_agent_notify
from starpulse.sessions.adapters.outbound.cursor_agent_identity import CursorAgentIdentity
from starpulse.sessions.ports.harness import RunningSession
from starpulse.sessions.ports.notify import Line, Registration
from starpulse.sessions.ports.session import SessionRefused


class CursorAgentSessions:
    name = "cursor"
    #: This project's Cursor sessions load skills from the same tree Claude Code does.
    skills_dir = ".claude/skills"

    def __init__(self, environ: Mapping[str, str] | None = None, transcripts: str | None = None) -> None:
        self.transcripts = Path(transcripts or cursor_sessions.DEFAULT_TRANSCRIPTS).expanduser()
        self._written = cursor_sessions.transcript_written(self.transcripts)

    def identity(self) -> CursorAgentIdentity:
        return CursorAgentIdentity(self.transcripts)

    def launch(self, task: str, verb: str, agent: tuple[str, str | None] | None, session: str) -> list[str]:
        # cursor-agent takes no id for a new chat, so `session` goes unused.
        # --force skips the interactive allowlist stall in a non-interactive terminal. Cursor's model ids carry their
        # effort, so only the model of `agent` is passed.
        model = ["--model", agent[0]] if agent else []
        return ["cursor-agent", *model, "--force", f"{verb} {task}"]

    def activity(self, assignee: str, now: float) -> dict[str, Any]:
        session = self.local_id(assignee)
        found = cursor_sessions.session_activity(self.transcripts, session, now=now) if session else None
        return {**found, "session": session} if found else {"state": "unknown"}

    def background_active_at(self, assignee: str) -> float | None:
        return None  # Cursor's transcript records no background command's launch or exit

    def transcript_written(self, session: str) -> float | None:
        return self._written(session)

    def entrypoint(self, session: str) -> str:
        return "cli" if self.identity().live(session) else ""

    def local_id(self, session: str) -> str:
        return session if self.identity().live(session) else ""

    def consumer_id(self, name: str) -> str:
        return ""  # Cursor conversations carry no holder URL a consumer could name.

    def consumer_ids(self, names: Collection[str]) -> set[str]:
        return set()

    def process(self, session: str) -> tuple[str, int] | None:
        return None  # no per-process registry, and a pid is never found by reading another process's environ.

    def running_session(self, holder: str) -> RunningSession | None:
        return None  # no per-process registry names the process to stop

    def stop(self, running: RunningSession) -> None:
        raise SessionRefused("Cursor Agent keeps no process registry, so no session of its is stopped")

    def socket(self, session: str) -> str | None:
        return None  # Cursor Agent opens no inbox socket.

    def notifier(
        self,
        resume: Sequence[str],
        delivered: Callable[[str, Sequence[Line]], None],
        refresh: Callable[[Registration], bool] | None = None,
    ) -> cursor_agent_notify.CursorAgentNotifier:
        return cursor_agent_notify.CursorAgentNotifier(
            resume=cursor_agent_notify.resume_with(resume),
            now=time.monotonic,
            delivered=delivered,
        )

    def refresh_with(
        self,
        since: Callable[[], float | None],
        task_of: Callable[[str], str | None],
        restart: Callable[[str, str], bool] | None,
        listening: Callable[[str], bool],
    ) -> Callable[[Registration], bool] | None:
        return None  # no per-process registry, so no process start to compare.

    def end_with(self, command: Sequence[str]) -> Callable[[str, str], bool] | None:
        return cursor_agent_notify.end_with(command)
