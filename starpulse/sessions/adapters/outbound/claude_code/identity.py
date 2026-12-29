"""Claude Code's answer to whether a session runs: its registry of running sessions."""

from pathlib import Path

from starpulse.event_log.sessions.claude_sessions import live_session, running_ids


class ClaudeCodeIdentity:
    def __init__(self, sessions: Path) -> None:
        self._sessions = sessions

    def live(self, session: str) -> bool:
        """Whether a running Claude Code process is registered for `session`, a session id or bridge URL."""
        return live_session(self._sessions, session)

    def running(self) -> set[str]:
        return running_ids(self._sessions)
