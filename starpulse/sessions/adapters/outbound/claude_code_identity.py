"""Claude Code's answer to which ids name one session: its registry of running sessions, then its transcripts."""

import functools
import json
import re
import time
from collections.abc import Callable
from pathlib import Path

from starpulse.event_log.claude_sessions import (
    BRIDGE_ID,
    MISS_TTL_S,
    TAIL_BYTES,
    live_session,
    record_of,
    running_session_ids,
    tail,
    transcript_path,
    transcript_paths,
)

_BRIDGE_FIELD = re.compile(r'"bridgeSessionId"\s*:\s*"([^"]+)"')
_NAME_FIELD = re.compile(r'"agentName"\s*:\s*"([^"]+)"')
_CONTINUED_FIELD = re.compile(r'"continuedInSessionId"\s*:\s*"([^"]+)"')
_TASK_NAME = re.compile(r"task-\d+", re.IGNORECASE)
_HEAD_BYTES = 16 * 1024
_RUN_UNDER_FIELD = '"session_id"'


def _head(path: Path) -> str:
    with path.open("rb") as transcript:
        return transcript.read(_HEAD_BYTES).decode(errors="replace")


def _ends(path: Path) -> str:
    try:
        return _head(path) + "\n".join(tail(path, TAIL_BYTES))
    except FileNotFoundError:
        return ""


def _task_name(name: str) -> str:
    # An auto-generated name ("branched session (branch)") is shared by unrelated sessions, so only a task name aliases.
    return name.lower() if _TASK_NAME.fullmatch(name) else ""


def _run_under(lines: list[str], session: str) -> frozenset[str]:
    """The other ids `session`'s own rows were written under: `/branch` moves the transcript to a new id while the
    process keeps exporting the old one as `session_id`. Rows copied from the original (`forkedFrom`) declare nothing."""
    found = set()
    for line in lines:
        if _RUN_UNDER_FIELD not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("sessionId") == session and "forkedFrom" not in row and row.get("session_id"):
            found.add(str(row["session_id"]))
    return frozenset(found)


@functools.lru_cache(maxsize=8192)
def _declared(
    path: Path, mtime_ns: int, size: int
) -> tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str]]:
    """The bridge ids, task names, continuing session ids (a `/model` switch writes `continued-in` into the old
    transcript) and run-under ids a transcript declares, read once per version of the file."""
    text = _ends(path)
    matches = map(BRIDGE_ID.fullmatch, _BRIDGE_FIELD.findall(text))
    return (
        frozenset(match[1] for match in matches if match),
        frozenset(filter(None, map(_task_name, _NAME_FIELD.findall(text)))),
        frozenset(_CONTINUED_FIELD.findall(text)),
        _run_under(text.split("\n"), path.stem),
    )


def _declared_in(path: Path | None) -> tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str]]:
    try:
        stat = path.stat() if path else None
    except FileNotFoundError:
        stat = None
    nothing = (frozenset(), frozenset(), frozenset(), frozenset())
    return _declared(path, stat.st_mtime_ns, stat.st_size) if path and stat else nothing


class ClaudeCodeIdentity:
    """Every id a Claude Code session answers to, and whether the harness confirms it running.

    A running session's own record declares its ids (`sessionId`, `bridgeSessionId`, `name`), so a hand-started
    session is known with no process or transcript read; the transcripts of a session that has ended or been resumed
    still give the bridge id and name it ran under.
    """

    def __init__(self, transcripts: Path, sessions: Path, clock: Callable[[], float] = time.monotonic) -> None:
        self._transcripts, self._sessions, self._clock = transcripts, sessions, clock
        self._kept: dict[str, tuple[float, frozenset[str], frozenset[str]]] = {}

    def aliases(self, session: str) -> frozenset[str]:
        """Every id a claim of `session` may name: for a bridge id or Remote Control URL, that bridge id; else the id,
        its lowercase, and each id its running record or transcripts declare."""
        if bridge := BRIDGE_ID.fullmatch(session):
            return frozenset({bridge[1]})
        return self._from_record(session) | self._from_transcripts(session) | {session, session.lower()}

    def own_ids(self, session: str) -> frozenset[str]:
        return frozenset(each for each in self.aliases(session) if not _TASK_NAME.fullmatch(each))

    def live(self, session: str) -> bool:
        """Whether a running Claude Code process is registered for `session`, by any id it declares."""
        return live_session(self._sessions, self.resolve(session))

    def resolve(self, session: str) -> str:
        """`session`, or for a bridge URL or id no running record carries, the id of the running session whose
        transcript declares it: a restart may give the same session a new bridge id."""
        bridge = BRIDGE_ID.fullmatch(session)
        if not bridge or record_of(self._sessions, session) is not None:
            return session
        declaring = running_session_ids(self._sessions, lambda sid: bridge[1] in self._bridges(sid))
        return next(declaring, session)

    def _bridges(self, session: str) -> frozenset[str]:
        # `transcript_path` lists the projects once for all of them.
        return _declared_in(transcript_path(self._transcripts, session))[0]

    def _from_record(self, session: str) -> frozenset[str]:
        if (record := record_of(self._sessions, session)) is None:
            return frozenset()
        bridge = BRIDGE_ID.fullmatch(str(record.get("bridgeSessionId") or ""))
        name = _task_name(str(record.get("name") or ""))
        # A session parked as a background job and that job's session carry one job id: the job continues the thread.
        job = str(record.get("jobId") or record.get("parkedJobId") or "")
        return frozenset(filter(None, (str(record.get("sessionId") or ""), bridge and bridge[1], name, job)))

    def _from_transcripts(self, session: str) -> frozenset[str]:
        kept = self._kept.get(session)
        if kept is None or self._clock() >= kept[0]:
            declared = [_declared_in(path) for path in transcript_paths(self._transcripts, session)]
            found = frozenset(each for sets in declared for ids in sets[:3] for each in ids)
            run_under = frozenset(each for sets in declared for each in sets[3])
            kept = self._kept[session] = (self._clock() + MISS_TTL_S, found, run_under)
        # An original resumed in a process of its own is a second session, not the branch that left it.
        return kept[1] | {each for each in kept[2] if record_of(self._sessions, each) is None}
