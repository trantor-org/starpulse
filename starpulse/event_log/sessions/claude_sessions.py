"""The one reader of Claude Code's session records and transcripts for StarPulse.

Claude Code keeps one record per running process, `<sessions>/<pid>.json`, and one transcript per session,
`<transcripts>/<project>/<session>.jsonl`. A record is of a running session only while its pid runs with the start
time the record holds (`procStart`), so a reused pid is no live session: every liveness answer here, a session's
process and its inbox socket, is that one check. A turn is a `user` or `assistant` entry of a transcript; Claude Code
ends each agent turn with a `system` entry (`turn_duration`) and writes an interrupt as a user entry. A later turn
means one is running. tmux redraws and the record's `status` say nothing reliable about it, so only the transcript
decides.
"""

import functools
import json
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import _starpulse_sessions
lazy import psutil

from starpulse.contracts.values.store_values import Activity

__all__ = [
    "DEFAULT_SESSIONS",
    "DEFAULT_TRANSCRIPTS",
    "entrypoint_of",
    "holder_activity",
    "session_activity_of",
    "last_turn",
    "listed_turns",
    "owner_uuid",
    "live_process",
    "live_session",
    "live_socket",
    "local_id",
    "session_activity",
    "sessions_dir",
    "terminal_halt",
    "transcript_written",
    "user_stopped",
    "user_wrote_at",
]

DEFAULT_TRANSCRIPTS = "~/.claude/projects"
"""Where Claude Code writes each session's transcript, read for a terminal halt: `[board] transcripts`."""
DEFAULT_SESSIONS = "~/.claude/sessions"
"""Where Claude Code registers each running session, `<pid>.json`, read for a live holder: `[board] sessions`."""

TURNS = frozenset({"user", "assistant"})
"""The `type` of a transcript entry that is a turn."""
TURN_END = "turn_duration"
"""The `subtype` of the `system` entry that closes a turn."""
INTERRUPT = "[Request interrupted"
SESSION_ID = re.compile(r"[\w-]+")
BRIDGE_ID = re.compile(r"(?:https?://\S+/)?(?:session|cse)_(\w+)/?")
TAIL_BYTES = 64 * 1024
BACKGROUND_TAIL_BYTES = 4 * 1024 * 1024
"""How far back `background_active_at` looks for a launch: one request's records outgrow `TAIL_BYTES`."""
TASK_ID = re.compile(r"<task-id>([\w-]+)</task-id>")
MESSAGE_CHARS = 2000
"""How much of a holder's latest report `session_activity` carries before an ellipsis."""
MISS_TTL_S = 30.0
"""How long a session with no transcript stays unlooked-for."""
RUNNING_MISS_TTL_S = 2.0
"""The same for a running session, whose transcript is about to appear."""
ABSENT_MISS_TTL_S = 3600.0
"""How long a miss stands for a session that runs no more: a transcript that never was would otherwise have every
project listed again on the next read."""
SNAPSHOT_TTL_S = 1.0
"""How long the session records read for one lookup serve the next: one wake's holder lookups share one read."""
_MISSES: dict[tuple[Path, str], float] = {}
_LISTINGS: dict[Path, tuple[float, dict[str, list[Path]]]] = {}
"""Each transcripts directory's last listing: when it was made and where it found each session's transcripts."""
_PROJECTS: dict[Path, dict[str, tuple[int, list[tuple[str, Path]]]]] = {}
"""Each transcripts directory's project directories as last scanned: the modification time each had, and its transcripts."""
SETTLE_NS = 2_000_000_000
"""A project directory modified this recently is scanned again: a second file may land before its timestamp ticks."""
_LISTING = threading.Lock()
_clock = time.monotonic


def _seconds(stamp: str) -> float:
    return datetime.fromisoformat(stamp).timestamp()


def _text(entry: dict[str, Any]) -> str:
    """The text of a user entry's message, whether Claude Code wrote it as a string or as content parts."""
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return " ".join(part.get("text", "") for part in parts if isinstance(part, dict))


def _ended(entry: dict[str, Any]) -> bool:
    if entry.get("type") == "system":
        return True
    return entry.get("type") == "user" and _text(entry).startswith(INTERRUPT)


def tail(path: Path, size: int) -> list[str]:
    """The whole lines in the last `size` bytes of `path`."""
    with path.open("rb") as transcript:
        start = max(0, path.stat().st_size - size)
        transcript.seek(max(0, start - 1))  # the byte before says whether `start` begins a line
        lines = transcript.read().decode(errors="replace").splitlines()
    return lines[1:] if start else lines


def _entries(folder: Path | str) -> list[os.DirEntry[str]] | None:
    """What `folder` holds, or None when it cannot be read (absent, unreadable or not a directory)."""
    try:
        with os.scandir(folder) as entries:
            return list(entries)
    except OSError:
        return None


def _list_transcripts(
    root: Path, session: str, gone: Path | None, max_age: float = RUNNING_MISS_TTL_S
) -> tuple[float, dict[str, list[Path]]]:
    """The last listing of the transcripts under `root`, made anew once it is `max_age` old or while it still holds
    `session` at `gone`, a path found missing.

    One listing answers every session asked for: a board read asks after thousands of them, and a search of every
    project directory for each would hold the interpreter lock for tens of seconds after a restart. A listing reads again
    only the project directories whose modification time moved since the last, since a transcript created or removed in
    one moves it.
    """
    with _LISTING:
        kept = _LISTINGS.get(root)
        stale = kept is None or _clock() >= kept[0] + max_age
        if stale or (gone is not None and gone in kept[1].get(session, ())):
            listed, paths = _clock(), {}
            scanned = _PROJECTS.get(root, {})
            projects = _PROJECTS[root] = {}
            settled = time.time_ns() - SETTLE_NS
            for project in _entries(root) or ():
                try:
                    changed = project.stat().st_mtime_ns
                except OSError:
                    continue  # removed since it was listed
                before = scanned.get(project.path)
                if before is None or before[0] != changed or changed > settled:
                    if (
                        entries := _entries(project.path)
                    ) is None:  # keep what was known; the next listing reads it again
                        before = (-1, before[1] if before else [])
                    else:
                        found = [
                            (entry.name.removesuffix(".jsonl"), Path(entry.path))
                            for entry in entries
                            if entry.name.endswith(".jsonl")
                        ]
                        before = (changed, found)
                projects[project.path] = before
                for name, path in before[1]:
                    paths.setdefault(name, []).append(path)
            kept = _LISTINGS[root] = (listed, paths)
        return kept


def transcript_path(root: Path, session: str, *, miss_ttl: float = MISS_TTL_S) -> Path | None:
    """`session`'s transcript under `root`, or None; a miss stands for `miss_ttl` seconds before it is looked for again."""
    if not SESSION_ID.fullmatch(session):
        return None
    key = (root, session)
    kept = _LISTINGS.get(root)
    known = next(iter(kept[1].get(session, ())), None) if kept else None
    if known is not None and known.exists():
        return known
    if known is None and (missed := _MISSES.get(key)) is not None and _clock() < missed + miss_ttl:
        return None
    listed, paths = _list_transcripts(root, session, known)
    path = next(iter(paths.get(session, ())), None)
    if path is None:
        _MISSES[key] = listed
    return path


def last_turn(root: Path, session: str, *, size: int = TAIL_BYTES, ends: bool = False) -> dict[str, Any] | None:
    """The newest timestamped turn of `session`'s transcript under `root`, or with `ends` the `system` entry that closes
    one; None when it has no transcript or none of its last `size` bytes is one (a transcript reaches 100 MB)."""
    path = transcript_path(root, session)
    if path is None:
        return None
    for line in reversed(tail(path, size)):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or not entry.get("timestamp"):
            continue
        if entry.get("type") in TURNS or (ends and entry.get("type") == "system" and entry.get("subtype") == TURN_END):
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


def transcript_written(root: Path) -> Callable[[str], float | None]:
    """A reader of when `<root>/<project>/<session>.jsonl` was last written; None for no session or no transcript."""

    def written(session: str) -> float | None:
        path = transcript_path(root, session)
        try:
            return path.stat().st_mtime if path is not None else None
        except FileNotFoundError:
            return None

    return written


def _by_user(entry: dict[str, Any]) -> bool:
    """Whether `entry` is a user turn of the main conversation, not one Claude Code wrote for itself."""
    return entry.get("type") == "user" and not any(entry.get(k) for k in ("isMeta", "isSidechain", "isCompactSummary"))


def _typed(entry: dict[str, Any]) -> bool:
    """Whether `entry` is a message the user typed: a program's line reaches a session through its inbox, as a peer's."""
    text = _text(entry) if _by_user(entry) else ""
    typed = (entry.get("origin") or {}).get("kind", "human") == "human"
    return typed and bool(text.strip()) and not text.startswith(INTERRUPT)


def user_stopped(root: Path, session: str) -> bool:
    """Whether the last thing the user did in `session` was to stop it: an interrupt with no message of theirs after
    it. A program's line reaches a session through its inbox, so its turn is a peer's, never the user's."""
    if (path := transcript_path(root, session)) is None:
        return False
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        if '"user"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if _by_user(entry) and _text(entry).startswith(INTERRUPT):
            return True
        if _typed(entry):
            return False
    return False


def user_wrote_at(root: Path, session: str, *, since: float, size: int = TAIL_BYTES) -> float | None:
    """When the user last typed a message in `session`, None when not after `since`. The transcript is read from its end,
    `size` bytes and then more, only as far back as `since`."""
    try:
        path = transcript_path(root, session)
        if path is None:  # a miss kept from before the transcript appeared would end a session its user just wrote in
            path = next(iter(_list_transcripts(root, session, None, 0.0)[1].get(session, ())), None)
        if path is None or path.stat().st_mtime <= since:
            return None
        whole = path.stat().st_size
        while True:
            for line in reversed(tail(path, size)):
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
    except OSError:  # removed since it was listed
        return None


def owner_uuid(root: Path, session: str) -> str:
    """The uuid of the account `session`'s conversation belongs to, as its transcript last says; empty when it says
    none, `OSError` when it cannot be read."""
    if (path := transcript_path(root, session)) is None:
        return ""
    for size in (TAIL_BYTES, path.stat().st_size):  # it is written again as the session runs, so mostly near the end
        for line in reversed(tail(path, size)):
            if '"session-owner"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("type") == "session-owner":
                return str(entry.get("accountUuid") or "")
    return ""


def last_report(root: Path, session: str, *, size: int = TAIL_BYTES) -> dict[str, str]:
    """`{"last_message", "last_message_at"}` of the newest assistant entry of `session`'s transcript that holds text,
    the text cut to `MESSAGE_CHARS`; empty when none of its last `size` bytes holds one."""
    path = transcript_path(root, session)
    for line in reversed(tail(path, size) if path is not None else []):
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


@functools.lru_cache(maxsize=512)
def _read_activity(
    root: Path, session: str, tail: int, mtime_ns: int, size: int, report: bool
) -> dict[str, Any] | None:
    """The activity of `session` without `idle_s`, with its `last_report` when `report` is set, keyed by its
    transcript's mtime and size: unchanged, it is read once."""
    entry = last_turn(root, session, size=tail, ends=True)
    if entry is None:
        return None
    said = last_report(root, session, size=tail) if report else {}
    state = Activity.IDLE if _ended(entry) else Activity.WORKING
    return {"state": state, "last_turn_at": entry["timestamp"], **said}


def _versions(paths: Sequence[Path]) -> list[tuple[int, int] | None]:
    """The `(mtime_ns, size)` of each of `paths`, None for one that cannot be read. One pass stats them all: a `stat`
    each would give up the interpreter lock and wait for it again each time."""
    return _starpulse_sessions.stats(paths) if paths else []


def _activity_at(
    root: Path, session: str, version: tuple[int, int] | None, tail: int, report: bool
) -> dict[str, Any] | None:
    return _read_activity(root, session, tail, *version, report) if version else None


def session_activity(
    root: Path, session: str, *, now: float, tail: int = TAIL_BYTES, miss_ttl: float = MISS_TTL_S
) -> dict[str, Any] | None:
    """`{"state": "idle", "last_turn_at", "idle_s"}` after a finished turn, `{"state": "working", "last_turn_at"}`
    mid-turn, each with the session's `last_report` when it has one; None when `session` names no transcript under
    `root` or none of its last `tail` bytes is a turn. The transcript is read once for each change of its mtime or size."""
    path = transcript_path(root, session, miss_ttl=miss_ttl)
    found = _activity_at(root, session, _versions([path])[0] if path else None, tail, True)
    if found is None:
        return None
    idle = {"idle_s": int(now - _seconds(found["last_turn_at"]))} if found["state"] == Activity.IDLE else {}
    return {**found, **idle}


def background_active_at(root: Path, session: str, *, since: float) -> float | None:
    """When a command or subagent `session` runs in the background last wrote its output file, its launch when the file
    is gone; None when it runs none. One runs when `session` put it in the background since `since`, when its running
    process started, and it has not ended: its transcript holds the launch and no completion notice or stop of it after.
    A launch of an earlier process died with that process. A command a subagent launches is recorded in the subagent's
    own transcript, and a launch more than `BACKGROUND_TAIL_BYTES` back is past the read: both read as none running."""
    times = []
    for launched, output in _backgrounds(root, session, since=since).values():
        try:
            times.append(max(launched, Path(output).stat().st_mtime) if output else launched)
        except OSError:
            times.append(launched)
    return max(times, default=None)


def _backgrounds(root: Path, session: str, *, since: float) -> dict[str, tuple[float, str]]:
    """Each background command or subagent `session` launched since `since` that has not ended, by id: its launch and
    output path."""
    path = transcript_path(root, session)
    running: dict[str, tuple[float, str]] = {}
    # a launch made by a script is recorded when the script returns, which can follow its notice
    ended: set[str] = set()
    for line in tail(path, BACKGROUND_TAIL_BYTES) if path is not None else []:
        if not any(
            mark in line
            for mark in ('"backgroundTaskId"', '"async_launched"', '"resumedAgentId"', "<task-id>", '"task_id"')
        ):
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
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


def sessions_dir(environ: Mapping[str, str]) -> Path:
    """Where Claude Code keeps one record per running process: `$CLAUDE_CONFIG_DIR/sessions`, else `~/.claude/sessions`."""
    return Path(environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "sessions"


@functools.cache
def _boot_time() -> float:
    return psutil.boot_time()


def _start_ticks(pid: int) -> int:
    """When `pid` started, in clock ticks since boot, as `procStart` records it. Linux reads it from the process's own
    `stat`: psutil's `create_time` reads the boot time, the whole of `/proc/stat`, on every call."""
    if sys.platform.startswith("linux"):
        return int(Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()[19])
    return round((psutil.Process(pid).create_time() - _boot_time()) * os.sysconf("SC_CLK_TCK"))


def _running(record: dict[str, Any]) -> bool:
    """Whether the recorded pid runs with the recorded start time, so a reused pid is not the session."""
    try:
        return _start_ticks(int(record["pid"])) == int(record["procStart"])
    except psutil.Error, OSError, KeyError, ValueError, TypeError:
        return False


_PARSED: dict[Path, tuple[tuple[int, int], Any]] = {}
_SNAPSHOTS: dict[Path, tuple[float, list[dict[str, Any]], dict[str, list[int]]]] = {}
"""Each directory's last read of its records: when, the records, and where among them each id they hold stands."""


def _parsed(entry: Path, version: tuple[int, int] | None) -> Any:
    """`entry` read and parsed, once for each change of its mtime or size: one holder lookup per held task would otherwise
    read every record again. Claude Code rewrites a record in place, so a read can catch it truncated or half written:
    that read is not kept, and the last whole parse stands until the next change reads it again; None when the file was
    never readable."""
    if version is None:
        return None
    cached = _PARSED.get(entry)
    if cached is not None and cached[0] == version:
        return cached[1]
    try:
        data = json.loads(entry.read_text())
    except OSError, ValueError:
        return cached[1] if cached else None
    _PARSED[entry] = (version, data)
    return data


def _indexed(records: list[dict[str, Any]]) -> dict[str, list[int]]:
    """Where each id `record_of` may match stands among `records`."""
    named: dict[str, list[int]] = {}
    for at, record in enumerate(records):
        bridge = record.get("bridgeSessionId")
        for name in (record.get("sessionId"), bridge, bridge and _bridge_key(bridge)):
            if name:
                named.setdefault(str(name), []).append(at)
    return named


def _snapshot(sessions: Path) -> tuple[list[dict[str, Any]], dict[str, list[int]]]:
    """The parsed records of `sessions` and their ids, listed and stat-ed once per `SNAPSHOT_TTL_S`: one wake's holder
    lookups share a read."""
    taken = _SNAPSHOTS.get(sessions)
    if taken is not None and _clock() - taken[0] < SNAPSHOT_TTL_S:
        return taken[1], taken[2]
    entries = sorted(sessions.glob("*.json"))
    present = set(entries)
    for gone in [path for path in list(_PARSED) if path.parent == sessions and path not in present]:
        _PARSED.pop(gone, None)
    records = [data for data in map(_parsed, entries, _versions(entries), strict=True) if isinstance(data, dict)]
    named = _indexed(records)
    _SNAPSHOTS[sessions] = (_clock(), records, named)
    return records, named


def _records(sessions: Path) -> list[dict[str, Any]]:
    return _snapshot(sessions)[0]


def _running_records(sessions: Path, match: Callable[[dict[str, Any]], bool]) -> Iterator[dict[str, Any]]:
    """The records `match` accepts whose process runs: liveness costs a process lookup, so it is read only for a match."""
    return (record for record in _records(sessions) if match(record) and _running(record))


def record_of(sessions: Path, session: str) -> dict[str, Any] | None:
    """The record of the running process that `session` names: a session id, a bridge id or a Remote Control URL."""
    if not session:
        return None
    records, named = _snapshot(sessions)
    last = session.rstrip("/").rpartition("/")[2]
    wanted = _bridge_key(session)
    for at in sorted({at for name in (session, last, wanted) for at in named.get(name, ())}):
        record = records[at]
        bridge = record.get("bridgeSessionId")
        names = session in (record.get("sessionId"), bridge) or bool(
            bridge and (session.rstrip("/").endswith(f"/{bridge}") or wanted == _bridge_key(bridge))
        )
        if names and _running(record):
            return record
    return None


def live_session(sessions: Path, session: str) -> bool:
    """Whether the process registered under `sessions` for `session` (its session id, bridge id or Remote Control URL) is still running."""
    if record_of(sessions, session) is not None:
        return True
    _SNAPSHOTS.pop(sessions, None)  # a session that just started registers after the shared snapshot was taken
    return record_of(sessions, session) is not None


def running_ids(sessions: Path) -> set[str]:
    """Every id `live_session` answers yes to: each running process's session id, and its bridge id under each prefix."""
    _SNAPSHOTS.pop(sessions, None)  # a session that just started registers after the shared snapshot was taken
    names: set[str] = set()
    for record in _running_records(sessions, lambda _: True):
        names.add(str(record.get("sessionId") or ""))
        if bridge := record.get("bridgeSessionId"):
            key = _bridge_key(bridge)
            names |= {str(bridge), key, f"session_{key}", f"cse_{key}"}
    return names - {""}


def entrypoint_of(sessions: Path) -> Callable[[str], str]:
    """The `entrypoint` of the running process of a session (any id `live_session` takes): `cli` for a herdr pane,
    `sdk-cli` for a Remote Control child, empty when none runs."""
    return lambda session: str((record_of(sessions, session) or {}).get("entrypoint") or "")


def live_process(sessions: Path) -> Callable[[str], tuple[str, int] | None]:
    """The local session id and pid of the running process of a session (any id `live_session` takes), None when none runs."""

    def find(session: str) -> tuple[str, int] | None:
        record = record_of(sessions, session)
        return (str(record["sessionId"]), int(record["pid"])) if record and record.get("sessionId") else None

    return find


def live_started(sessions: Path) -> Callable[[str], float | None]:
    """When the running process of a session (any id `live_session` takes) started, epoch seconds, None when none runs."""

    def find(session: str) -> float | None:
        record = record_of(sessions, session)
        return float(record["startedAt"]) / 1000 if record and record.get("startedAt") else None

    return find


def live_socket(sessions: Path) -> Callable[[str], str | None]:
    """The inbox socket of the running process of a session, from Claude Code's per-process records in `sessions`."""

    def find(session: str) -> str | None:
        records = _running_records(
            sessions, lambda record: record.get("sessionId") == session and bool(record.get("messagingSocketPath"))
        )
        record = next(records, None)
        return str(record["messagingSocketPath"]) if record else None

    return find


def socket_runs(sessions: Path) -> Callable[[str], bool]:
    """Whether a running process's record carries `socket`: a resumed session names its new id in a registration before
    its record adopts it, so the socket is the one name both hold."""
    return lambda socket: (
        bool(socket)
        and next(_running_records(sessions, lambda record: record.get("messagingSocketPath") == socket), None)
        is not None
    )


def _bridge_key(bridge: object) -> str:
    """A bridge id without its `session_` or `cse_` prefix: a resumed session's record keeps the one its transcript
    holds while its claude.ai URL names the other, so only the rest names the same bridge."""
    found = BRIDGE_ID.fullmatch(str(bridge or ""))
    return found[1] if found else str(bridge or "")


def local_id(sessions: Path, assignee: str) -> str:
    """The transcript id of the running session `assignee` names: itself, or the session whose record carries the
    bridge id a claude.ai URL ends in, under either prefix; empty when no running session's record names it."""
    bridge = assignee.rstrip("/").rsplit("/", 1)[-1] if assignee.startswith("http") else ""
    if not bridge:
        return assignee
    wanted = _bridge_key(bridge)
    record = next(_running_records(sessions, lambda record: _bridge_key(record.get("bridgeSessionId")) == wanted), None)
    return str(record.get("sessionId", "")) if record else ""


def local_ids(sessions: Path, bridges: Collection[str]) -> set[str]:
    """The transcript ids of the running sessions whose records carry one of the `bridges` ids, from one read of the records."""
    wanted = set(filter(None, map(_bridge_key, bridges)))
    if not wanted:
        return set()
    records = _running_records(sessions, lambda record: _bridge_key(record.get("bridgeSessionId")) in wanted)
    return {str(record.get("sessionId", "")) for record in records}


def _place(root: Path, session: str, cwd: object) -> None:
    """Puts in the last listing the transcript a running session's `cwd` places it at: a session started or moved since
    then is read by one stat, not by listing every project directory again."""
    kept = _LISTINGS.get(root)
    if kept is None or not cwd or not SESSION_ID.fullmatch(session):
        return
    path = root / re.sub(r"[^A-Za-z0-9]", "-", str(cwd)) / f"{session}.jsonl"
    if path.exists():
        with _LISTING:
            kept[1][session] = [path]


def _kept(root: Path, sessions: Collection[str]) -> dict[str, tuple[int, int]]:
    """The `(mtime_ns, size)` of each of `sessions`' transcripts the last listing holds and that is still there."""
    listed = [(session, path) for session in sessions for path in _LISTINGS[root][1].get(session, ())]
    found = zip(listed, _versions([path for _, path in listed]), strict=True)
    # reversed, so of a session with two transcripts the first listed stands
    return {session: version for (session, _), version in reversed(list(found)) if version}


def listed_turns(transcripts: Path, sessions: Path, asked: Sequence[tuple[str, float | None]]) -> list[str | None]:
    """The `last_turn_at` of each `(assignee, stopped_for)` asked, for a read of every session: one with no transcript
    costs no listing of every project directory. The last listing answers, else where a running record's `cwd` places
    the transcript. A session that runs no more is listed for again only when that listing is older than `stopped_for`,
    the seconds since it settled or ended, or with neither, `ABSENT_MISS_TTL_S` old."""
    named = [(local_id(sessions, assignee), stopped_for) for assignee, stopped_for in asked]
    known = {session for session, _ in named if SESSION_ID.fullmatch(session)}
    if known and transcripts not in _LISTINGS:
        _list_transcripts(transcripts, "", None)
    found = _kept(transcripts, known) if known else {}
    for session, stopped_for in named:
        if session not in known or session in found:
            continue
        if (record := record_of(sessions, session)) is not None:
            _place(transcripts, session, record.get("cwd"))
        else:
            max_age = ABSENT_MISS_TTL_S if stopped_for is None else stopped_for
            _list_transcripts(transcripts, session, None, max_age)
        found |= _kept(transcripts, [session])
    turns = (_activity_at(transcripts, session, found.get(session), TAIL_BYTES, False) for session, _ in named)
    return [turn["last_turn_at"] if turn else None for turn in turns]


def holder_activity(transcripts: Path, sessions: Path, assignee: str, *, now: float) -> dict[str, Any] | None:
    """`session_activity` of the session holding a task, whether its assignee is the local session id or the claude.ai
    URL of its bridge, with that local id as `session`; None when the holder is not a running session with a transcript."""
    session = local_id(sessions, assignee)
    listed = (kept := _LISTINGS.get(transcripts)) is not None and session in kept[1]
    miss_ttl = MISS_TTL_S
    # a listed transcript needs no placing, so its record's scan and process lookup are not paid
    if session and not listed:
        if (record := record_of(sessions, session)) is None:
            miss_ttl = ABSENT_MISS_TTL_S
        else:
            _place(transcripts, session, record.get("cwd"))
            miss_ttl = RUNNING_MISS_TTL_S  # its transcript may have appeared since a read missed it
    activity = session_activity(transcripts, session, now=now, miss_ttl=miss_ttl)
    return activity and {**activity, "session": session}


def session_activity_of(transcripts: Path, sessions: Path, assignee: str, *, now: float) -> dict[str, Any]:
    """`holder_activity`, or `{"state": "unknown"}` when the holder is no running session with a transcript."""
    return holder_activity(transcripts, sessions, assignee, now=now) or {"state": Activity.UNKNOWN}
