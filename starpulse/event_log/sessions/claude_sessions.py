"""What the lines of a Claude Code transcript say, read on the machine of its session's account through that account's
adapter; StarPulse opens none on its own disk.

Claude Code keeps one transcript per session, `<config>/projects/<project>/<session>.jsonl`. A turn is a `user` or
`assistant` entry of it; an interrupt is written as a user entry. Nothing here says whether a session or its turn runs.
"""

import json
import re
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from typing import Any

__all__ = [
    "backgrounds",
    "last_active",
    "last_typed",
    "process_started",
    "report_of",
    "stopped_at",
    "terminal_halt",
    "turn_of",
]

TURNS = frozenset({"user", "assistant"})
"""The `type` of a transcript entry that is a turn."""
INTERRUPT = "[Request interrupted"
TAIL_BYTES = 64 * 1024
BACKGROUND_TAIL_BYTES = 4 * 1024 * 1024
"""How far back a launch of background work is looked for: one request's records outgrow `TAIL_BYTES`."""
TASK_ID = re.compile(r"<task-id>([\w-]+)</task-id>")
MESSAGE_CHARS = 2000
"""How much of a holder's latest report `report_of` carries before an ellipsis."""


def _seconds(stamp: str) -> float:
    return datetime.fromisoformat(stamp).timestamp()


def _text(entry: dict[str, Any]) -> str:
    """The text of a user entry's message, whether Claude Code wrote it as a string or as content parts."""
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return " ".join(part.get("text", "") for part in parts if isinstance(part, dict))


def turn_of(lines: Sequence[str]) -> dict[str, Any] | None:
    """The newest timestamped turn among a transcript's last `lines`; None when none is one."""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or not entry.get("timestamp"):
            continue
        if entry.get("type") in TURNS:
            return entry
    return None


TERMINAL_HALTS = ("Autocompact is thrashing",)
"""How the halts that end a session for good open: Claude Code writes each as a synthetic error reply."""


def terminal_halt(last_turn: Callable[[str], dict | None]) -> Callable[[str], tuple[float, str] | None]:
    """The moment and text of the terminal halt a session's transcript ends its turns with, from `last_turn`, the
    session's newest transcript turn; None when its last turn is any other or it has none."""

    def halt(session: str) -> tuple[float, str] | None:
        turn = last_turn(session)
        return _halt(turn) if turn is not None else None

    return halt


def _halt(turn: dict) -> tuple[float, str] | None:
    message = turn.get("message") or {}
    texts = [part.get("text", "") for part in message.get("content") or [] if isinstance(part, dict)]
    text = "".join(texts)
    synthetic = turn.get("isApiErrorMessage") and message.get("model") == "<synthetic>"
    if not synthetic or not text.startswith(TERMINAL_HALTS):
        return None
    return datetime.fromisoformat(turn["timestamp"]).timestamp(), text


def _by_user(entry: dict[str, Any]) -> bool:
    """Whether `entry` is a user turn of the main conversation, not one Claude Code wrote for itself."""
    return entry.get("type") == "user" and not any(entry.get(k) for k in ("isMeta", "isSidechain", "isCompactSummary"))


def _typed(entry: dict[str, Any]) -> bool:
    """Whether `entry` is a message the user typed: a program's line reaches a session through its inbox, as a peer's."""
    text = _text(entry) if _by_user(entry) else ""
    typed = (entry.get("origin") or {}).get("kind", "human") == "human"
    return typed and bool(text.strip()) and not text.startswith(INTERRUPT)


def stopped_at(newest_first: Iterable[dict[str, Any]]) -> float | None:
    """When the user stopped the session of a transcript's entries, if that was the last thing they did in it: an interrupt
    with no message of theirs after it; None otherwise. A program's line reaches a session through its inbox, so its turn is
    a peer's, never the user's."""
    for entry in newest_first:
        if _by_user(entry) and _text(entry).startswith(INTERRUPT):
            return _seconds(entry["timestamp"]) if entry.get("timestamp") else 0.0
        if _typed(entry):
            return None
    return None


def last_typed(end_of: Callable[[int], list[str]], whole: int, *, since: float, size: int = TAIL_BYTES) -> float | None:
    """When the user last typed a message in a transcript of `whole` bytes, the whole lines of whose last bytes `end_of`
    reads; None when not after `since`. It is read from its end, `size` bytes and then more, only as far back as `since`."""
    while True:
        for line in reversed(end_of(size)):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or not entry.get("timestamp"):
                continue
            at = _seconds(entry["timestamp"])
            if at <= since:
                return None
            if _typed(entry):
                return at
        if size >= whole:
            return None
        size *= 8


def report_of(lines: Sequence[str]) -> dict[str, str]:
    """`{"last_message", "last_message_at"}` of the newest assistant entry among a transcript's last `lines` that holds
    text, the text cut to `MESSAGE_CHARS`; empty when none does."""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant" or not entry.get("timestamp"):
            continue
        parts = ((entry.get("message") or {}).get("content")) or []
        text = "\n".join(p["text"] for p in parts if isinstance(p, dict) and p.get("type") == "text" and p.get("text"))
        if text.strip():
            cut = text if len(text) <= MESSAGE_CHARS else text[:MESSAGE_CHARS] + "…"
            return {"last_message": cut, "last_message_at": entry["timestamp"]}
    return {}


#: The start hooks of a process; a `/clear` or a compaction runs one in the same process.
_PROCESS_STARTS = frozenset({"SessionStart:startup", "SessionStart:resume"})
#: What a line about a background command or subagent holds.
BACKGROUND_MARKS = ('"backgroundTaskId"', '"async_launched"', '"resumedAgentId"', "<task-id>", '"task_id"')


def last_active(running: Iterable[tuple[float, float | None]]) -> float | None:
    """When the newest of background work was last active, from each one's launch and its output file's last write: the
    later of the two, the launch when the file is gone and the write None. None when nothing runs."""
    return max((max(launched, written or launched) for launched, written in running), default=None)


def process_started(entries: Iterable[dict[str, Any]]) -> float:
    """When the newest process of a transcript's session started, as its start hook left it in `entries`; 0.0 with none."""
    marks = (entry for entry in entries if entry.get("type") == "attachment")
    starts = (each for each in marks if (each.get("attachment") or {}).get("hookName") in _PROCESS_STARTS)
    return max((_seconds(each["timestamp"]) for each in starts), default=0.0)


def backgrounds(entries: Iterable[dict[str, Any]], *, since: float) -> dict[str, tuple[float, str]]:
    """Each background command or subagent that `entries` of a transcript, oldest first, launched since `since` and that
    has not ended, by id: its launch and output path."""
    running: dict[str, tuple[float, str]] = {}
    # a launch made by a script is recorded when the script returns, which can follow its notice
    ended: set[str] = set()
    for entry in entries:
        result = entry.get("toolUseResult")
        if isinstance(result, dict):
            resumed = result.get("resumedAgentId")  # a message to an ended subagent runs it again
            ended.discard(resumed)
            agent = result.get("agentId") if result.get("status") == "async_launched" else None
            started = result.get("backgroundTaskId") or agent or resumed
            if started and started not in ended and (launched := _seconds(entry["timestamp"])) >= since:
                running[started] = (launched, str(result.get("backgroundOutputPath") or result.get("outputFile") or ""))
            running.pop(result.get("task_id"), None)  # a TaskStop
        # the notice is queued, then handed to the turn as a user entry or an attachment
        notice = entry.get("content") or (entry.get("attachment") or {}).get("prompt") or _text(entry)
        if isinstance(notice, str) and notice.startswith("<task-notification>"):
            for done in TASK_ID.findall(notice):
                ended.add(done)
                running.pop(done, None)
    return running
