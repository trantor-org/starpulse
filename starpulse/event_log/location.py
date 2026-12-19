"""Where a config keeps its history store, without importing the database stack: `serve` reads it before its first child starts."""

import hashlib
import os
from pathlib import Path

__all__ = ["DEFAULT_FILE", "WRITER_WAIT_S", "database_url", "sqlite_file", "writer_socket_path"]

#: The file a config without `database_url` keeps its history in, beside the config.
DEFAULT_FILE = "starpulse-history.sqlite"

#: The most a caller waits for the store's writer, the wait a write has for the store's lock, in seconds.
WRITER_WAIT_S = 30.0

#: The longest path of a Unix socket every platform binds, with room to spare.
_LONGEST_SOCKET_PATH = 100


def database_url(configured: str | None, directory: Path) -> str:
    """The configured URL, else a SQLite file `DEFAULT_FILE` in `directory`."""
    return configured or f"sqlite:///{(directory / DEFAULT_FILE).resolve()}"


def sqlite_file(url: str) -> Path:
    """The file a `sqlite:///` URL names. Raises `ValueError` for any other URL, the one kind StarPulse stores history in."""
    scheme, separator, path = url.partition(":///")
    if not (scheme.startswith("sqlite") and separator and path):
        raise ValueError("the history store must be a sqlite:/// file: StarPulse supports no other database")
    return Path(path.partition("?")[0])


def writer_socket_path(database: str | Path) -> Path:
    """The writer's socket beside the store file `database`, or, where that path is too long to bind, one in `/tmp`
    named by it."""
    store = Path(database).resolve()
    beside = store.with_name(f"{store.name}.writer.sock")
    if len(os.fsencode(beside)) <= _LONGEST_SOCKET_PATH:
        return beside
    return Path("/tmp") / f"starpulse-writer-{hashlib.sha256(os.fsencode(store)).hexdigest()[:16]}.sock"
