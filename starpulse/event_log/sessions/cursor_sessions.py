"""The one reader of Cursor Agent's session transcripts for StarPulse.

Cursor Agent writes one transcript per conversation, ``<projects>/<project-slug>/agent-transcripts/<id>/<id>.jsonl``,
in the same record shape Claude Code writes (``user``/``assistant``/``system`` entries, a ``system`` entry of subtype
``turn_duration`` closing a turn). Unlike Claude Code, Cursor Agent keeps no per-process registry
(``<sessions>/<pid>.json``), so there is no pid to confirm a conversation's process is still running; this module
never reads a process's ``/proc/<pid>/environ`` to find one. A conversation counts as live while its transcript is
still being written: a turn with heavy tool use can run minutes between writes, so the window is generous.
"""

import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from starpulse.event_log.sessions.claude_sessions import tail

__all__ = [
    "DEFAULT_TRANSCRIPTS",
    "LIVE_WINDOW_S",
    "SESSION_ID",
    "TAIL_BYTES",
    "closed",
    "helper_over",
    "last_turn_at",
    "live",
    "running",
    "transcript_path",
    "transcript_written",
    "turn_over",
]

DEFAULT_TRANSCRIPTS = "~/.cursor/projects"
"""Where Cursor Agent writes each conversation's transcript, read for a terminal transcript: `[board] transcripts`."""

SESSION_ID = re.compile(r"[\w-]+")
TURNS = frozenset({"user", "assistant"})
TURN_END = "turn_duration"
TAIL_BYTES = 64 * 1024
#: How long a transcript may go unwritten and still count as its conversation running: a tool-heavy turn can run
#: minutes between writes, so this is generous rather than tight.
LIVE_WINDOW_S = 600.0


def transcript_path(root: Path, session: str) -> Path | None:
    """``<root>/<project>/agent-transcripts/<session>/<session>.jsonl``; ``None`` for none. A resumed conversation is
    written whole under the folder it resumes in, so of two copies this is the one written last."""
    if not SESSION_ID.fullmatch(session):
        return None
    copies = root.glob(f"*/agent-transcripts/{session}/{session}.jsonl")
    return max(copies, key=lambda path: _written(path) or 0, default=None)


def _text(entry: dict[str, Any]) -> str:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return " ".join(part.get("text", "") for part in parts if isinstance(part, dict))


def _last_turn(path: Path, *, size: int = TAIL_BYTES) -> dict[str, Any] | None:
    for line in reversed(tail(path, size)):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or not entry.get("timestamp"):
            continue
        if entry.get("type") in TURNS or (entry.get("type") == "system" and entry.get("subtype") == TURN_END):
            return entry
    return None


def transcript_written(root: Path) -> Callable[[str], float | None]:
    """A reader of when ``<root>/<project>/agent-transcripts/<session>/<session>.jsonl`` was last written; ``None`` for
    no session or no transcript."""

    def written(session: str) -> float | None:
        path = transcript_path(root, session)
        return None if path is None else _written(path)

    return written


def _written(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except FileNotFoundError, NotADirectoryError:
        return None


def _recent(written: float | None, now: float, window: float) -> bool:
    return written is not None and 0 <= now - written < window


def live(root: Path, session: str, *, now: float, window: float = LIVE_WINDOW_S) -> bool:
    """Whether ``session``'s transcript under ``root`` was written within ``window`` seconds of ``now``.

    Cursor Agent keeps no process registry, so a transcript still being appended is the one sign its conversation is
    running: a conversation that ended leaves its transcript's last write behind it, untouched from then on.
    """
    return _recent(transcript_written(root)(session), now, window)


def running(root: Path, *, now: float) -> set[str]:
    """The sessions `live` answers yes to, of every transcript under ``root``."""
    named = ((each.name, each / f"{each.name}.jsonl") for each in root.glob("*/agent-transcripts/*"))
    return {session for session, path in named if _recent(_written(path), now, LIVE_WINDOW_S)}


def turn_over(root: Path, session: str) -> bool:
    """Whether the last record of ``session``'s transcript closes a turn; a prompt or a step after it opens the next."""
    path = transcript_path(root, session)
    return path is not None and closed(tail(path, TAIL_BYTES))


def helper_over(root: Path, session: str, helper: str, since: float) -> bool:
    """Whether ``helper``, which ``session`` launched in the background at ``since``, has ended: its own transcript,
    under the session's, closed a turn since. A session with no transcript under ``root`` has no helper to read here, so
    each reads ended."""
    if (path := transcript_path(root, session)) is None or not SESSION_ID.fullmatch(helper):
        return True
    own = path.parent / "subagents" / f"{helper}.jsonl"
    written = _written(own)
    return written is not None and written >= since and closed(tail(own, TAIL_BYTES))


def closed(lines: Sequence[str]) -> bool:
    """Whether the last record among a transcript's ``lines`` closes a turn."""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        return isinstance(entry, dict) and entry.get("type") == "turn_ended"
    return False


def last_turn_at(root: Path, session: str) -> str | None:
    """When the last turn of ``session`` was written; ``None`` when it names no transcript under ``root`` or none of its
    tail is a turn."""
    path = transcript_path(root, session)
    entry = _last_turn(path) if path else None
    return entry["timestamp"] if entry else None
