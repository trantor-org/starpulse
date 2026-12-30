"""A session's Claude Code transcript records, split by the task each belongs to.

The signals StarPulse stores keep no tool arguments and no message text, so a consumer that needs a tool call's input
and result reads the transcript: `<transcripts>/<project>/<session>.jsonl`, in `[board] transcripts`, or on the machine
of the session's account, through that account's multiplexer adapter. Nothing is stored; the files are read when asked
(Transcript Records Are Read From the Files, Not Stored ADR).

Attribution is `session_health.attributed`'s: a record's `gitBranch` that names a task, and a shell command or a
`Skill` call's arguments that an `[analytics] claims` pattern matches, claim that task for the records after them, and
the records before the first claim join the first task. A session that names no task is one group under `None`.
"""

import base64
import glob
import json
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any

from starpulse.contracts.events.adapter_records import TaskKeys
from starpulse.contracts.sessions.signals import CLAUDE_CODE, Signal, claimed
from starpulse.event_log.sessions import claude_sessions
from starpulse.harness.model.activity import SHELLS, elide_heredocs
from starpulse.harness.model.analytics import Analytics
from starpulse.history.model.session_health import attributed
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError

__all__ = ["records_by_task", "session_records", "session_records_through", "user_wrote_through"]

_RECORD = "record"
#: The bytes of a file one command reads: as base64, the 8 MiB of output that herdr, the least of the adapters, keeps.
_PIECE = 6 * 1024 * 1024
#: Seconds one command of a read may take before its machine counts as unreachable. A slow link takes over a minute to
#: carry one piece.
_READ_S = 300.0
#: Each copy of the transcript of session `$2` under the config directory `$1`, as its size and path ended by a NUL.
_COPIES = """
for file in "${1:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}}"/projects/*/"$2".jsonl; do
    if [ -f "$file" ]; then printf '%s %s\\0' "$(wc -c < "$file")" "$file"; fi
done
"""
#: `$3` bytes of the file `$1` from byte `$2`, counted from 1.
_BYTES = 'tail -c "+$2" -- "$1" | head -c "$3" | base64 | tr -d "\\n"'


def session_records(root: Path, session: str) -> list[dict[str, Any]] | None:
    """One session's records across every copy of its transcript under `root`, or None when it has none."""
    if not _names_a_file(session):
        return None
    return _merged(
        [_parsed(path.read_bytes()) for path in sorted(root.glob(f"*/{glob.escape(session)}.jsonl"))],
    )


def session_records_through(route: Multiplexer, env: Mapping[str, str], session: str) -> list[dict[str, Any]] | None:
    """`session_records` of the machine `route` reaches, under the Claude Code config directory there that the account's
    `env` names, else that machine's own. A file of any size is read whole, in pieces. Raises `MultiplexerError` when
    the machine cannot be read."""
    if not _names_a_file(session):
        return None
    found, piece = _copies_through(route, env, session)
    return _merged(
        [
            _parsed(b"".join(piece(path, start, min(_PIECE, size - start)) for start in range(0, size, _PIECE)))
            for size, path in found
        ]
    )


def user_wrote_through(
    route: Multiplexer, env: Mapping[str, str], session: str, *, since: float, size: int = claude_sessions.TAIL_BYTES
) -> float | None:
    """`claude_sessions.user_wrote_at` of the machine `route` reaches. Each copy is read from its end, `size` bytes and
    then more, only as far back as `since`. Raises `MultiplexerError` when the machine cannot be read."""
    if not _names_a_file(session):
        return None
    found, piece = _copies_through(route, env, session)

    def end_of(path: str, whole: int, asked: int) -> list[str]:
        start = max(0, whole - asked)
        first = max(0, start - 1)  # the byte before says whether `start` begins a line
        read = b"".join(piece(path, at, min(_PIECE, whole - at)) for at in range(first, whole, _PIECE))
        lines = read.decode(errors="replace").split("\n")
        return lines[1:] if start else lines

    typed = (
        claude_sessions.last_typed(partial(end_of, path, whole), whole, since=since, size=size) for whole, path in found
    )
    return max((at for at in typed if at is not None), default=None)


def _copies_through(
    route: Multiplexer, env: Mapping[str, str], session: str
) -> tuple[list[tuple[int, str]], Callable[[str, int, int], bytes]]:
    """The size and path of each copy of `session`'s transcript on `route`'s machine, in path order, and what reads a
    piece of one there."""

    def ran(script: str, *args: str) -> str:
        done = route.run(["sh", "-c", script, "sh", *args], PurePosixPath("/"), timeout=_READ_S)
        if done.exit_code:
            raise MultiplexerError(done.output.strip() or f"the command exited {done.exit_code}")
        return done.output

    def piece(path: str, start: int, length: int) -> bytes:
        output = ran(_BYTES, path, str(start + 1), str(length))
        try:
            read = base64.b64decode(output, validate=True)
        except ValueError:
            read = b""
        if len(read) != length:  # the pipe's status is its last command's, so a failed read shows only here
            raise MultiplexerError(f"{path} was not read whole: {output[:200].strip()}")
        return read

    listing = ran(_COPIES, env.get("CLAUDE_CONFIG_DIR", ""), session)
    *entries, rest = listing.split("\0")
    found = [entry.split(maxsplit=1) for entry in entries]
    # standard error is in the output, so a warning or a file `wc` cannot open shows as an entry that is not two parts
    if rest or not all(len(each) == 2 and each[0].isdigit() for each in found):
        raise MultiplexerError(f"the transcripts were not listed: {listing.replace(chr(0), ' ').strip()}")
    return [(int(size), path) for size, path in sorted(found, key=lambda each: each[1])], piece


def _names_a_file(session: str) -> bool:
    return bool(session) and Path(session).name == session


def _merged(copies: list[list[dict[str, Any]]]) -> list[dict[str, Any]] | None:
    """The records of `copies` of one transcript, or None when there is none.

    Resuming a session from another checkout writes a second `<session>.jsonl` that re-stamps the original's recent
    records under the same `uuid`, so the copies are read earliest-started first and a later copy adds only the uuids
    not yet seen."""
    if not copies:
        return None
    seen: set[str] = set()
    merged: list[dict[str, Any]] = []
    for records in sorted(copies, key=_started):
        for record in records:
            uuid = record.get("uuid")
            if isinstance(uuid, str):
                if uuid in seen:
                    continue
                seen.add(uuid)
            merged.append(record)
    return merged


def records_by_task(
    records: list[dict[str, Any]], keys: TaskKeys, analytics: Analytics
) -> dict[str | None, list[dict[str, Any]]]:
    """`records` grouped by the task each belongs to, in the order the tasks are first named."""
    signals: list[Signal] = []
    branch: str | None = None
    for index, record in enumerate(records):
        given = record.get("gitBranch")
        if isinstance(given, str) and given != branch:
            branch = given
            signals.append(Signal(CLAUDE_CODE, "", "branch", index, f"{index}:branch", branch, name=given))
        signals.extend(
            Signal(CLAUDE_CODE, "", "claim", index, f"{index}:claim", branch, name=task)
            for task in _claims(record, keys, analytics)
        )
        signals.append(Signal(CLAUDE_CODE, "", _RECORD, index, f"{index}:{_RECORD}", branch, name=str(index)))
    groups: dict[str | None, list[dict[str, Any]]] = {}
    for task, signal in attributed(signals, keys) if signals else ():
        if signal.kind == _RECORD:
            groups.setdefault(task, []).append(records[int(signal.name)])
    return groups


def _parsed(transcript: bytes) -> list[dict[str, Any]]:
    records = []
    # a record holds U+2028 unescaped, so only a newline ends one
    for line in transcript.decode(errors="replace").split("\n"):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _started(records: list[dict[str, Any]]) -> str:
    return min((r["timestamp"] for r in records if isinstance(r.get("timestamp"), str)), default="")


def _claims(record: dict[str, Any], keys: TaskKeys, analytics: Analytics) -> list[str]:
    """The tasks the shell commands and `Skill` calls of `record` claim."""
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    found = []
    for block in content if isinstance(content, list) else ():
        if not isinstance(block, dict) or block.get("type") != "tool_use" or not isinstance(block.get("input"), dict):
            continue
        name, given = block.get("name"), block["input"]
        text = given.get("command") if name in SHELLS else given.get("args") if name == "Skill" else None
        if isinstance(text, str) and (task := claimed(elide_heredocs(text), analytics.claims, keys)) is not None:
            found.append(task)
    return found
