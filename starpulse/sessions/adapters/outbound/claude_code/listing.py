"""Claude Code's own listing of the sessions running on this machine, `claude agents --json`.

It answers for a session no account's adapter opened. It costs a process of its own, about 0.3 s, so nothing asks it on a
timer: the questions one wake asks share a listing, and a caller that can wait names an older one.
"""

import functools
import json
import logging
import subprocess
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: How old a listing may be and still say what runs.
FRESH_S = 1.0
_TIMEOUT_S = 20.0
#: Set in a session's environment, it turns the listing off.
_DISABLES = "CLAUDE_CODE_DISABLE_AGENT_VIEW"
_CONFIG_DIR = "CLAUDE_CONFIG_DIR"


@dataclass(frozen=True)
class ListedSession:
    """A running session as Claude Code lists it."""

    session: str
    pid: int
    name: str
    cwd: str
    started: float | None


def _ask(environ: Mapping[str, str]) -> str | None:
    """What Claude Code prints; empty on a machine without it, which runs none, and None when it does not answer."""
    env = {name: value for name, value in environ.items() if name != _DISABLES}
    try:
        done = subprocess.run(
            ["claude", "agents", "--json"], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=_TIMEOUT_S, check=False,
        )  # fmt: skip
    except FileNotFoundError:
        return "[]"
    except (OSError, subprocess.TimeoutExpired) as error:
        logger.warning("cannot list Claude Code's sessions: %s", error)
        return None
    if done.returncode:
        logger.warning("cannot list Claude Code's sessions: exit %s: %s", done.returncode, done.stderr.strip()[:200])
        return None
    return done.stdout


def _session(row: Mapping[str, object]) -> ListedSession | None:
    session, pid, started = row.get("sessionId"), row.get("pid"), row.get("startedAt")
    # a background session that ended stays listed, with no process
    if not isinstance(session, str) or not session or not isinstance(pid, int):
        return None
    return ListedSession(
        session,
        pid,
        str(row.get("name") or ""),
        str(row.get("cwd") or ""),
        started / 1000 if isinstance(started, int | float) else None,
    )


def _parsed(said: str | None) -> tuple[ListedSession, ...] | None:
    if said is None:
        return None
    try:
        return tuple(found for row in json.loads(said) if (found := _session(row)))
    except ValueError, TypeError, AttributeError:
        logger.warning("Claude Code's listing of its sessions is not one: %s", said[:200])
        return None


class ClaudeCodeListing:
    """The listing, asked by one caller at a time, whom the others wait for."""

    def __init__(self, environ: Mapping[str, str], clock: Callable[[], float] = time.monotonic) -> None:
        self._environ, self._clock = environ, clock
        self._asking = threading.Lock()
        self._kept: tuple[float, tuple[ListedSession, ...] | None] | None = None

    def rows(self, max_age: float | None = None) -> Sequence[ListedSession] | None:
        """Each running session, as listed at most `max_age` seconds ago, else `FRESH_S`; None when Claude Code does not
        say, so no session is taken for ended."""
        with self._asking:
            asked = self._clock()
            if self._kept is None or asked - self._kept[0] >= (FRESH_S if max_age is None else max_age):
                self._kept = (asked, _parsed(_ask(self._environ)))
            return self._kept[1]

    def find(self, session: str, max_age: float | None = None) -> ListedSession | None:
        return next((row for row in self.rows(max_age) or () if row.session == session), None)

    def live(self, session: str) -> bool:
        """Whether `session` runs; one Claude Code cannot answer for counts as running, so none is started beside it."""
        rows = self.rows()
        return bool(session) and (rows is None or any(row.session == session for row in rows))

    def running(self) -> set[str]:
        """Each session's id; none when Claude Code does not say."""
        return {row.session for row in self.rows() or ()}


@functools.lru_cache(maxsize=8)
def _shared(environ: tuple[tuple[str, str], ...]) -> ClaudeCodeListing:
    return ClaudeCodeListing(dict(environ))


def elsewhere(environ: Mapping[str, str], config_dirs: Iterable[str]) -> Callable[[Collection[str]], bool]:
    """Whether one of the sessions given may run on another of `config_dirs` than `environ`'s own: Claude Code lists the
    sessions of its own config directory alone, and says nothing of one it cannot answer for."""

    def folder(config_dir: str | None) -> Path:
        return Path(config_dir or "~/.claude").expanduser()

    own = folder(environ.get(_CONFIG_DIR))
    # asked for a directory that is not there, Claude Code would make it
    others = {each for name in config_dirs if (each := folder(name)) != own and each.is_dir()}
    listings = [listing_of({**environ, _CONFIG_DIR: str(each)}) for each in sorted(others)]

    def may_run(sessions: Collection[str]) -> bool:
        said = (listing.rows() for listing in listings)
        return any(rows is None or any(row.session in sessions for row in rows) for rows in said)

    return may_run


def listing_of(environ: Mapping[str, str]) -> ClaudeCodeListing:
    """The one listing this process keeps for `environ`, so its adapters share each answer."""
    return _shared(tuple(sorted(environ.items())))
