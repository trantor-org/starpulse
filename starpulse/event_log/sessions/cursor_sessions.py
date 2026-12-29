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
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from starpulse.contracts.values.store_values import Activity
from starpulse.event_log.sessions.claude_sessions import tail

__all__ = [
    "DEFAULT_TRANSCRIPTS",
    "LIVE_WINDOW_S",
    "live",
    "running",
    "session_activity",
    "transcript_path",
    "transcript_written",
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
    """``<root>/<project>/agent-transcripts/<session>/<session>.jsonl``, the first match; ``None`` for none."""
    if not SESSION_ID.fullmatch(session):
        return None
    return next(root.glob(f"*/agent-transcripts/{session}/{session}.jsonl"), None)


def _text(entry: dict[str, Any]) -> str:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return " ".join(part.get("text", "") for part in parts if isinstance(part, dict))


def _ended(entry: dict[str, Any]) -> bool:
    if entry.get("type") == "system":
        return True
    return entry.get("type") == "user" and _text(entry).startswith("[Request interrupted")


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


def session_activity(root: Path, session: str, *, now: float) -> dict[str, Any] | None:
    """``{"state": "idle", "last_turn_at", "idle_s"}`` after a finished turn, ``{"state": "working", "last_turn_at"}``
    mid-turn; ``None`` when ``session`` names no transcript under ``root`` or none of its tail is a turn."""
    path = transcript_path(root, session)
    if path is None:
        return None
    entry = _last_turn(path)
    if entry is None:
        return None
    state = Activity.IDLE if _ended(entry) else Activity.WORKING
    result: dict[str, Any] = {"state": state, "last_turn_at": entry["timestamp"]}
    if state == Activity.IDLE:
        result["idle_s"] = int(now - datetime.fromisoformat(entry["timestamp"]).timestamp())
    return result
