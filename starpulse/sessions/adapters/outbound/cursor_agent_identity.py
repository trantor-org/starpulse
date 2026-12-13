"""Cursor Agent's answer to which ids name one session: its conversation id, confirmed live by its own transcript.

Cursor Agent keeps no per-process registry (unlike Claude Code's ``<sessions>/<pid>.json``), so identity here never
reads a process's ``/proc/<pid>/environ``: a conversation is the one id (``CURSOR_CONVERSATION_ID``) and it is live
while its own transcript is still being written (`starpulse.event_log.cursor_sessions.live`).
"""

import time
from collections.abc import Callable
from pathlib import Path

from starpulse.event_log import cursor_sessions


class CursorAgentIdentity:
    """A Cursor conversation answers only to its own id: Cursor Agent assigns no bridge or alternate name for one."""

    def __init__(self, transcripts: Path, clock: Callable[[], float] = time.time) -> None:
        self._transcripts, self._clock = transcripts, clock

    def aliases(self, session: str) -> frozenset[str]:
        return frozenset({session, session.lower()})

    def own_ids(self, session: str) -> frozenset[str]:
        return self.aliases(session)

    def live(self, session: str) -> bool:
        """Whether `session`'s transcript is still being written (`cursor_sessions.LIVE_WINDOW_S`)."""
        return cursor_sessions.live(self._transcripts, session, now=self._clock())
