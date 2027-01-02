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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError

logger = logging.getLogger(__name__)

#: How old a listing may be and still say what runs.
FRESH_S = 1.0
_TIMEOUT_S = 20.0
#: Set in a session's environment, it turns the listing off.
_DISABLES = "CLAUDE_CODE_DISABLE_AGENT_VIEW"
#: Prints the sessions Claude Code lists on a machine, under the config directory `$1`, else that machine's own.
_THERE = f"""unset {_DISABLES}; [ -z "$1" ] || export CLAUDE_CONFIG_DIR="$1"; claude agents --json 2>/dev/null"""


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
                rows = _parsed(self._said())
                self._kept = (self._clock(), rows)  # aged from its answer, so a slow listing is reused too
            return self._kept[1]

    def _said(self) -> str | None:
        return _ask(self._environ)

    def find(self, session: str, max_age: float | None = None) -> ListedSession | None:
        return next((row for row in self.rows(max_age) or () if row.session == session), None)

    def live(self, session: str) -> bool:
        """Whether `session` runs; one Claude Code cannot answer for counts as running, so none is started beside it."""
        rows = self.rows()
        return bool(session) and (rows is None or any(row.session == session for row in rows))

    def running(self) -> set[str]:
        """Each session's id; none when Claude Code does not say."""
        return {row.session for row in self.rows() or ()}


class _ListingThere(ClaudeCodeListing):
    """The listing of the machine `route` reaches, for the sessions of `config_dir`."""

    def __init__(self, route: Multiplexer, config_dir: str) -> None:
        super().__init__({})
        self._route, self._config_dir = route, config_dir

    def _said(self) -> str | None:
        command = ["sh", "-c", _THERE, "sh", self._config_dir]
        try:
            done = self._route.run(command, PurePosixPath("/"), timeout=_TIMEOUT_S)
        except MultiplexerError as error:
            logger.warning("cannot list Claude Code's sessions: %s", error)
            return None
        if done.exit_code:  # a machine that has no `claude` for this command says nothing of what runs there
            logger.warning("cannot list Claude Code's sessions: exit %s: %s", done.exit_code, done.output[:200])
            return None
        return done.output


@functools.lru_cache(maxsize=32)
def listing_through(route: Multiplexer, config_dir: str) -> ClaudeCodeListing:
    """The one listing this process keeps of `route`'s machine for `config_dir`, empty for that machine's own."""
    return _ListingThere(route, config_dir)


@functools.lru_cache(maxsize=8)
def _shared(environ: tuple[tuple[str, str], ...]) -> ClaudeCodeListing:
    return ClaudeCodeListing(dict(environ))


def listing_of(environ: Mapping[str, str]) -> ClaudeCodeListing:
    """The one listing this process keeps for `environ`, so its adapters share each answer."""
    return _shared(tuple(sorted(environ.items())))
