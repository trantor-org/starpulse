"""Cursor Agent's answer to whether a session runs: its conversation's own transcript.

Cursor Agent keeps no per-process registry (unlike Claude Code's ``<sessions>/<pid>.json``), so identity here never
reads a process's ``/proc/<pid>/environ``: a conversation (``CURSOR_CONVERSATION_ID``) is live
while its own transcript is still being written (`starpulse.event_log.sessions.cursor_sessions.live`).
"""

import time
from collections.abc import Callable
from pathlib import Path

from starpulse.event_log.sessions import cursor_sessions


class CursorAgentIdentity:
    def __init__(self, transcripts: Path, clock: Callable[[], float] = time.time) -> None:
        self._transcripts, self._clock = transcripts, clock

    def live(self, session: str) -> bool:
        """Whether `session`'s transcript is still being written (`cursor_sessions.LIVE_WINDOW_S`)."""
        return cursor_sessions.live(self._transcripts, session, now=self._clock())

    def running(self) -> set[str]:
        return cursor_sessions.running(self._transcripts, now=self._clock())
