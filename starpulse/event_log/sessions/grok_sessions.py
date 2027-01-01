"""The one reader of what Grok Build writes of its sessions, under ``<GROK_HOME>/agent-host``.

``sessions/<id>/`` is a session's folder, written as it goes: it holds ``grok-started-run`` while a turn runs and
``grok-last-active-at`` from its first. The transcript, ``projects/<slug>/agent-transcripts/<id>/<id>.jsonl``, cannot
tell a running turn: Grok writes it only for a session with hooks, a whole turn once it has ended, and closes none. A
helper's, ``subagents/<helper>.jsonl`` beside it, ends in the ``turn_ended`` line Cursor's transcripts do.
"""

from pathlib import Path

from starpulse.event_log.sessions import cursor_sessions
from starpulse.event_log.sessions.claude_sessions import tail

__all__ = ["RUNNING", "STARTED", "helper_over", "last_turn_at", "turn_over", "written"]

#: The file a session's folder holds while one of its turns runs.
RUNNING = "grok-started-run"
#: The file naming when the session last began or ended a turn.
STARTED = "grok-last-active-at"


def _folder(root: Path, session: str) -> Path | None:
    return root / "sessions" / session if cursor_sessions.SESSION_ID.fullmatch(session) else None


def written(root: Path, session: str) -> float | None:
    """When anything of ``session``'s folder was last written; ``None`` for no session or no folder."""
    if (folder := _folder(root, session)) is None:
        return None
    times: list[float] = []
    for file in folder.glob("*"):
        try:
            times.append(file.stat().st_mtime)
        except FileNotFoundError:  # a turn's marker, removed as it ends
            continue
    return max(times, default=None)


def turn_over(root: Path, session: str) -> bool:
    """Whether ``session`` has begun a turn and none runs."""
    folder = _folder(root, session)
    return folder is not None and (folder / STARTED).exists() and not (folder / RUNNING).exists()


def last_turn_at(root: Path, session: str) -> str | None:
    """When ``session`` last began or ended a turn; ``None`` when it has no folder under ``root``."""
    if (folder := _folder(root, session)) is None:
        return None
    try:
        return (folder / STARTED).read_text().strip() or None
    except FileNotFoundError:
        return None


def helper_over(root: Path, session: str, helper: str, since: float) -> bool:
    """Whether ``helper`` of ``session`` has closed a turn since ``since``; one with no transcript yet still runs."""
    if not all(map(cursor_sessions.SESSION_ID.fullmatch, (session, helper))):
        return True
    for own in root.glob(f"projects/*/agent-transcripts/{session}/subagents/{helper}.jsonl"):
        if own.stat().st_mtime >= since and cursor_sessions.closed(tail(own, cursor_sessions.TAIL_BYTES)):
            return True
    return False
