"""A session's Claude Code transcript records, split by the task each belongs to, and what else is read of a session's
files on its account's machine, Cursor's and Grok Build's among them.

The signals StarPulse stores keep no tool arguments and no message text, so a consumer that needs a tool call's input
and result reads the transcript, `<config>/projects/<project>/<session>.jsonl` on the machine of the session's account,
through that account's multiplexer adapter; StarPulse opens no session file on its own disk. Nothing is stored; the files
are read when asked (Transcript Records Are Read From the Files, Not Stored ADR).

Attribution is `session_health.attributed`'s: a record's `gitBranch` that names a task, and a shell command or a
`Skill` call's arguments that an `[analytics] claims` pattern matches, claim that task for the records after them, and
the records before the first claim join the first task. A session that names no task is one group under `None`.
"""

import base64
import json
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any

from starpulse.contracts.events.adapter_records import TaskKeys
from starpulse.contracts.sessions.signals import CLAUDE_CODE, Signal, claimed
from starpulse.event_log.sessions import claude_sessions, cursor_sessions, grok_sessions
from starpulse.harness.model.activity import SHELLS, elide_heredocs
from starpulse.harness.model.analytics import Analytics
from starpulse.history.model.session_health import attributed
from starpulse.sessions.ports.harness import Reach
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError

__all__ = [
    "CommandFailed",
    "account_settings_through",
    "background_active_through",
    "cursor_helper_through",
    "cursor_written_through",
    "cursor_tail_through",
    "grok_helper_through",
    "grok_over_through",
    "grok_written_through",
    "last_turn",
    "owner_through",
    "records_by_task",
    "session_records_through",
    "tail_through",
    "user_wrote_through",
    "written_through",
]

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
#: Sets `file` to the newest copy of the transcript of session `$2` under the config directory `$1`, else ends.
_NEWEST = """
file=$(ls -tL "${1:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}}"/projects/*/"$2".jsonl 2>/dev/null | head -n 1)
[ -n "$file" ] || exit 0
"""
#: The last `$3` bytes of it.
_TAIL = _NEWEST + 'tail -c "$3" "$file" | base64 | tr -d "\\n"'
#: Its lines that match `$3`, then those of its last `$4` bytes that match `$5`.
_MARKED = _NEWEST + '{ grep -a -E "$3" "$file"; tail -c "$4" "$file" | grep -a -E "$5"; } | base64 | tr -d "\\n"'
#: When each file given, or the one it links to, was last written, a line each, empty for one that is gone; GNU `stat`,
#: else BSD.
_WRITTEN = 'for file; do stat -L -c %Y "$file" 2>/dev/null || stat -L -f %m "$file" 2>/dev/null || echo; done'
#: How many seconds ago `$file` was written; GNU `stat`, else BSD.
_AGE = 'echo "$(($(date +%s) - $(stat -L -c %Y "$file" 2>/dev/null || stat -L -f %m "$file")))"\n'
#: `_AGE` of the newest copy of the transcript of session `$2`.
_WRITTEN_AGO = _NEWEST + _AGE
#: That, then its last entry saying which account owns the conversation.
_OWNER = _WRITTEN_AGO + '''grep -a -E '"type": *"session-owner"' "$file" | tail -n 1 | base64 | tr -d "\\n"'''
#: `_AGE` of the newest transcript of the Cursor session `$2` under the home `$1`, else that machine's own.
_CURSOR_WRITTEN_AGO = (
    """
file=$(ls -tL "${1:-$HOME}"/.cursor/projects/*/agent-transcripts/"$2"/"$2".jsonl 2>/dev/null | head -n 1)
[ -n "$file" ] || exit 0
"""
    + _AGE
)
#: The account signed in by the `.claude.json` of the config directory `$1` and home `$2`, else the machine's own of
#: each: its `oauthAccount` up to the uuid, since the file holds megabytes beside it. Nothing where it names none.
_SIGNED_IN = """
file="${1:-${CLAUDE_CONFIG_DIR:-${2:-$HOME}}}/.claude.json"
[ -f "$file" ] || exit 0
named='"oauthAccount"[[:space:]]*:[[:space:]]*{[^{}]*"accountUuid"[[:space:]]*:[[:space:]]*"[^"]*"'
grep -a -A20 '"oauthAccount"' "$file" | tr -d '\\n' | LC_ALL=C grep -a -o "$named" | head -n 1
"""
#: Of the helper transcript `$file`: how many seconds ago it was written, an empty line for one not written, then its
#: last `$4` bytes.
_HELPER_END = """
at=$(stat -L -c %Y "$file" 2>/dev/null || stat -L -f %m "$file" 2>/dev/null)
if [ -n "$at" ]; then
    echo "$(($(date +%s) - at))"
    tail -c "$4" "$file" | base64 | tr -d "\\n"
else
    echo
fi
"""
#: `_HELPER_END` of the helper `$3` of the Cursor session `$2` under the home `$1`, else that machine's own. Of two copies
#: of the session's transcript, its helper is the one beside the copy written last. Nothing for a session with none there.
_CURSOR_HELPER = (
    """
parent=$(ls -tL "${1:-$HOME}"/.cursor/projects/*/agent-transcripts/"$2"/"$2".jsonl 2>/dev/null | head -n 1)
[ -n "$parent" ] || exit 0
file=${parent%/*}/subagents/$3.jsonl
"""
    + _HELPER_END
)
#: Sets `agents` to Grok Build's folder under its home `$1`, else that machine's own.
_GROK = 'agents="${1:-${GROK_HOME:-$HOME/.grok}}/agent-host"\n'
#: `_AGE` of the newest file of the folder of the Grok session `$2`.
_GROK_WRITTEN_AGO = (
    _GROK
    + """file=$(ls -tL "$agents"/sessions/"$2"/* 2>/dev/null | head -n 1)
[ -n "$file" ] || exit 0
"""
    + _AGE
)
#: Prints `over` where the Grok session `$2` has begun a turn and none runs.
_GROK_OVER = (
    _GROK
    + f"""folder="$agents/sessions/$2"
[ -f "$folder/{grok_sessions.STARTED}" ] && [ ! -e "$folder/{grok_sessions.RUNNING}" ] && echo over
exit 0
"""
)
#: `_HELPER_END` of the helper `$3` of the Grok session `$2`. Nothing for a session with no folder there.
_GROK_HELPER = (
    _GROK
    + """[ -d "$agents/sessions/$2" ] || exit 0
file=$(ls -tL "$agents"/projects/*/agent-transcripts/"$2"/subagents/"$3".jsonl 2>/dev/null | head -n 1)
"""
    + _HELPER_END
)
#: The last `$3` bytes of the newest copy of the transcript of the Cursor session `$2` under the home `$1`, else that
#: machine's own. Nothing for a session with none there.
_CURSOR_TAIL = """
file=$(ls -tL "${1:-$HOME}"/.cursor/projects/*/agent-transcripts/"$2"/"$2".jsonl 2>/dev/null | head -n 1)
[ -n "$file" ] || exit 0
tail -c "$3" "$file" | base64 | tr -d "\\n"
"""
#: Seconds one of these reads may take.
_TIMEOUT_S = 30.0


class CommandFailed(MultiplexerError):
    """The machine ran the command of a read, which failed or said something else: the machine itself answers."""


def session_records_through(route: Multiplexer, env: Mapping[str, str], session: str) -> list[dict[str, Any]] | None:
    """One session's records across every copy of its transcript on the machine `route` reaches, or None when it has
    none there, under the Claude Code config directory there that the account's `env` names, else that machine's own. A
    file of any size is read whole, in pieces. Raises `MultiplexerError` when the machine cannot be read."""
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
    """When the user last typed a message in `session` on the machine `route` reaches, None when not after `since`. Each
    copy is read from its end, `size` bytes and then more, only as far back as `since`. Raises `MultiplexerError` when the
    machine cannot be read."""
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
    ran = partial(_ran, route, timeout=_READ_S)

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


def written_through(route: Multiplexer, env: Mapping[str, str], session: str) -> int | None:
    """How many seconds ago the transcript of `session` on the machine `route` reaches was written, None when it has
    none there. Raises `MultiplexerError` when that machine cannot be read."""
    if not _names_a_file(session):
        return None
    return _seconds(_ran(route, _WRITTEN_AGO, env.get("CLAUDE_CONFIG_DIR", ""), session))


def cursor_written_through(route: Multiplexer, env: Mapping[str, str], session: str) -> int | None:
    """`written_through` of the Cursor `session`, under the home the account's `env` names, else that machine's own."""
    if not _names_a_file(session):
        return None
    return _seconds(_ran(route, _CURSOR_WRITTEN_AGO, env.get("HOME", ""), session))


def owner_through(route: Multiplexer, env: Mapping[str, str], session: str) -> tuple[int, str] | None:
    """The uuid of the account the conversation `session` belongs to, as its transcript on `route`'s machine last says,
    after how many seconds ago that was written; None when it says none there. Raises `MultiplexerError` when that
    machine cannot be read."""
    if not _names_a_file(session):
        return None
    age, _, entry = _ran(route, _OWNER, env.get("CLAUDE_CONFIG_DIR", ""), session).partition("\n")
    try:
        records = _parsed(base64.b64decode(entry, validate=True))
    except ValueError as error:  # standard error is in the output
        raise MultiplexerError(f"the transcript was not read: {entry[:200].strip()}") from error
    uuid = str(records[0].get("accountUuid") or "") if records else ""
    return (_seconds(age) or 0, uuid) if uuid else None


def account_settings_through(route: Multiplexer, env: Mapping[str, str]) -> bytes:
    """As much of the `.claude.json` of the account `env` opens on the machine `route` reaches as says who is signed in,
    empty when none is. Raises `MultiplexerError` when that machine cannot be read."""
    said = _ran(route, _SIGNED_IN, env.get("CLAUDE_CONFIG_DIR", ""), env.get("HOME", "")).strip()
    if said and not said.startswith('"oauthAccount"'):  # standard error is in the output
        raise MultiplexerError(f"the account's settings were not read: {said[:200]}")
    return f"{{{said}}}}}".encode() if said else b""


def _seconds(output: str) -> int | None:
    if not output.strip():
        return None
    try:
        return int(output)
    except ValueError as error:  # standard error is in the output
        raise CommandFailed(f"the transcript's age was not read: {output[:200].strip()}") from error


def tail_through(route: Multiplexer, env: Mapping[str, str], session: str, size: int) -> list[str]:
    """The lines in the last `size` bytes of `session`'s transcript on the machine `route` reaches, the first maybe cut;
    empty when it has none there. Raises `MultiplexerError` when that machine cannot be read."""
    if not _names_a_file(session):
        return []
    return _lines(route, _TAIL, env.get("CLAUDE_CONFIG_DIR", ""), session, str(size))


def last_turn(session: str, *, reach: Reach) -> dict[str, Any] | None:
    """The newest turn of `session`'s transcript, read where `reach` finds its machine; None where it finds none or the
    transcript holds none. Raises `MultiplexerError` when that machine cannot be read."""
    if not (machine := reach(session)):
        return None
    account, route = machine
    return claude_sessions.turn_of(tail_through(route, account.env, session, claude_sessions.TAIL_BYTES))


def background_active_through(route: Multiplexer, env: Mapping[str, str], session: str) -> float | None:
    """When a command or subagent `session` runs in the background on the machine `route` reaches last wrote its output
    file, its launch when the file is gone; None when it runs none. One runs when `session` put it in the background since
    the newest process its transcript starts, and it has not ended: the transcript holds the launch and no completion
    notice or stop of it after. A command a subagent launches is recorded in the subagent's own transcript, and a launch
    more than `BACKGROUND_TAIL_BYTES` back is past the read: both read as none running. Raises `MultiplexerError` when
    that machine cannot be read."""
    if not _names_a_file(session):
        return None
    lines = _lines(
        route,
        _MARKED,
        env.get("CLAUDE_CONFIG_DIR", ""),
        session,
        '"SessionStart:(startup|resume)"',
        str(claude_sessions.BACKGROUND_TAIL_BYTES),
        "|".join(claude_sessions.BACKGROUND_MARKS),
    )
    records = _parsed("\n".join(lines).encode())
    since = claude_sessions.process_started(records)
    running = list(claude_sessions.backgrounds(records, since=since).values())
    if not running:
        return None
    written = _ran(route, _WRITTEN, *(output for _, output in running)).split("\n")
    times = zip(running, written, strict=False)
    return claude_sessions.last_active((launched, float(at) if at.isdigit() else None) for (launched, _), at in times)


def cursor_tail_through(route: Multiplexer, env: Mapping[str, str], session: str) -> list[str]:
    """The lines at the end of the transcript of the Cursor `session` on the machine `route` reaches, under the home the
    account's `env` names, else that machine's own, the first maybe cut; empty when it has none there. Raises
    `MultiplexerError` when that machine cannot be read."""
    return _lines(route, _CURSOR_TAIL, env.get("HOME", ""), session, str(cursor_sessions.TAIL_BYTES))


def cursor_helper_through(
    route: Multiplexer, env: Mapping[str, str], session: str, helper: str
) -> tuple[int | None, list[str]] | None:
    """Of the transcript of the `helper` of the Cursor `session` on the machine `route` reaches, under the home the
    account's `env` names, else that machine's own: the seconds since it was written, None for one not written, and the
    lines of its end. None when `session` has no transcript there. Raises `MultiplexerError` when that machine cannot be
    read."""
    return _helper(route, _CURSOR_HELPER, env.get("HOME", ""), session, helper)


def grok_written_through(route: Multiplexer, env: Mapping[str, str], session: str) -> int | None:
    """How many seconds ago the folder of the Grok `session` on the machine `route` reaches was written, None when it has
    none there. Raises `MultiplexerError` when that machine cannot be read."""
    if not _names_a_file(session):
        return None
    return _seconds(_ran(route, _GROK_WRITTEN_AGO, _grok_home(env), session))


def grok_over_through(route: Multiplexer, env: Mapping[str, str], session: str) -> bool:
    """Whether the Grok `session` on the machine `route` reaches has begun a turn and none runs. Raises
    `MultiplexerError` when that machine cannot be read."""
    return _ran(route, _GROK_OVER, _grok_home(env), session).strip() == "over"


def grok_helper_through(
    route: Multiplexer, env: Mapping[str, str], session: str, helper: str
) -> tuple[int | None, list[str]] | None:
    """`cursor_helper_through` of a Grok session, None when it has no folder there."""
    return _helper(route, _GROK_HELPER, _grok_home(env), session, helper)


def _grok_home(env: Mapping[str, str]) -> str:
    """The Grok home the account's `env` names; empty for the machine's own."""
    if home := env.get("GROK_HOME"):
        return home
    return f"{env['HOME']}/.grok" if env.get("HOME") else ""


def _helper(
    route: Multiplexer, script: str, home: str, session: str, helper: str
) -> tuple[int | None, list[str]] | None:
    output = _ran(route, script, home, session, helper, str(cursor_sessions.TAIL_BYTES))
    if not output:
        return None
    age, _, end = output.partition("\n")
    if not age:
        return None, []
    try:
        return int(age), base64.b64decode(end, validate=True).decode(errors="replace").split("\n")
    except ValueError as error:  # standard error is in the output
        raise MultiplexerError(f"the helper's transcript was not read: {output[:200].strip()}") from error


def _ran(route: Multiplexer, script: str, *args: str, timeout: float = _TIMEOUT_S) -> str:
    done = route.run(["sh", "-c", script, "sh", *args], PurePosixPath("/"), timeout=timeout)
    if done.exit_code:
        raise CommandFailed(done.output.strip() or f"the command exited {done.exit_code}")
    return done.output


def _lines(route: Multiplexer, script: str, *args: str) -> list[str]:
    output = _ran(route, script, *args)
    try:
        read = base64.b64decode(output, validate=True)
    except ValueError as error:  # standard error is in the output
        raise MultiplexerError(f"the transcript was not read: {output[:200].strip()}") from error
    return read.decode(errors="replace").split("\n")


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
