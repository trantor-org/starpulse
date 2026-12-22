"""Names the processes holding a store's write lock when a writer gives up on a locked database.

A migrate announces itself with a flock on `<database>.migrating` and writes its pid there, so `migration` names it
without `/proc/locks`."""

import fcntl
import logging
import os
from collections.abc import Generator
from contextlib import contextmanager
from itertools import pairwise
from pathlib import Path

from sqlalchemy import Engine, event

logger = logging.getLogger(__name__)


def holders(database: str) -> list[int]:
    """The pids holding a write lock on the store's `-shm` file, where sqlite takes its WAL write lock."""
    try:
        inode = str(os.stat(f"{database}-shm").st_ino)
        lines = Path("/proc/locks").read_text().splitlines()
    except OSError:
        return []
    fields = [line.split() for line in lines]
    return [int(f[4]) for f in fields if len(f) >= 7 and f[3] == "WRITE" and f[5].rsplit(":", 1)[-1] == inode]


def _argv(pid: int) -> list[str]:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")[:-1]
    except OSError:
        return []


def _command(pid: int) -> str:
    return " ".join(_argv(pid))[:200] or "?"


def _marker(database: str) -> str:
    return f"{database}.migrating"


@contextmanager
def migrating(database: str) -> Generator[None]:
    """Holds the flock that tells `migration` a migrate of the store `database` is under way; it ends with the process."""
    with open(_marker(database), "a") as marker:
        fcntl.flock(marker, fcntl.LOCK_EX)
        marker.truncate(0)
        print(os.getpid(), file=marker, flush=True)
        yield


def _announced(database: str) -> bool:
    try:
        with open(_marker(database)) as marker:
            fcntl.flock(marker, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except OSError:  # a migrate holds it, or it cannot be told: `/proc/locks` answers
        return True
    return False


def migration(database: str) -> str | None:
    """Names the `starpulse migrate` run under way on the store `database`, or None when none is.

    The run's pid is read from its marker: a read of `/proc/locks` can miss a held lock while others come and go."""
    if not _announced(database):
        return None
    try:
        pid = int(Path(_marker(database)).read_text())
    except OSError, ValueError:  # the marker's holder has not written its pid yet
        return None
    for script, verb in pairwise(_argv(pid)):
        if Path(script).name == "starpulse" and verb == "migrate":
            return f"starpulse migrate (pid {pid}, {script}) is migrating the store"
    return None


def log_holders_on_lock(engine: Engine) -> None:
    """Logs who holds the write lock whenever a statement on `engine` fails as locked, and adds the migration holding
    it to the error's detail."""
    if not (database := engine.url.database) or database == ":memory:":
        return

    def on_error(context) -> None:
        if "database is locked" in str(context.original_exception):
            held = "; ".join(f"pid {pid} ({_command(pid)})" for pid in holders(database)) or "no holder found"
            logger.warning("database is locked: write lock held by %s", held)
            if context.sqlalchemy_exception is not None and (named := migration(database)):
                context.sqlalchemy_exception.add_detail(named)

    event.listen(engine, "handle_error", on_error)
