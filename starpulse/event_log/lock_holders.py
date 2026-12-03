"""Names the processes holding a store's write lock when a writer gives up on a locked database."""

import logging
import os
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


def _command(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")[:200]
    except OSError:
        return "?"


def log_holders_on_lock(engine: Engine) -> None:
    """Logs who holds the write lock whenever a statement on `engine` fails as locked."""
    if not (database := engine.url.database) or database == ":memory:":
        return

    def on_error(context) -> None:
        if "database is locked" in str(context.original_exception):
            held = "; ".join(f"pid {pid} ({_command(pid)})" for pid in holders(database)) or "no holder found"
            logger.warning("database is locked: write lock held by %s", held)

    event.listen(engine, "handle_error", on_error)
