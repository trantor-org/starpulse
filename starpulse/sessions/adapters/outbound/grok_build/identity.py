"""Grok Build's session identity: it lists no process, so a conversation is live while its folder is still written
(`starpulse.event_log.sessions.grok_sessions.written`).
"""

import time
from collections.abc import Callable
from pathlib import Path

from starpulse.event_log.sessions import cursor_sessions, grok_sessions


class GrokBuildIdentity:
    def __init__(self, agents: Path, clock: Callable[[], float] = time.time) -> None:
        self._agents, self._clock = agents, clock

    def live(self, session: str) -> bool:
        """Whether `session`'s folder was written within `cursor_sessions.LIVE_WINDOW_S`."""
        written = grok_sessions.written(self._agents, session)
        return written is not None and 0 <= self._clock() - written < cursor_sessions.LIVE_WINDOW_S

    def running(self) -> set[str]:
        return {folder.name for folder in (self._agents / "sessions").glob("*") if self.live(folder.name)}
