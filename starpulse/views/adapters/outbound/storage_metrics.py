"""The disk the server's own store, archive and Board hold, as a Prometheus metric."""

import os
import sqlite3
import stat
import threading
import time
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine

from starpulse.board.adapters import native_docs
from starpulse.board.adapters.native_doc_index import DocIndex

#: A walk of the Board is thousands of stats; a scrape past this span reads the last one while the next walk runs.
CACHE_S = 60.0


#: The span of a gauge that is read from the log: under the 15 s scrape interval, so a scrape reads the last scrape's text.
SCRAPE_CACHE_S = 10.0


def _size(path: Path, follow_symlinks: bool) -> int:
    """The bytes of a regular file, 0 for anything else or a file gone or unreadable since it was listed."""
    try:
        info = path.stat(follow_symlinks=follow_symlinks)
    except OSError:
        return 0
    return info.st_size if stat.S_ISREG(info.st_mode) else 0


def _tree_bytes(root: Path) -> int:
    return sum(_size(Path(base, name), False) for base, _, names in os.walk(root) for name in names)


def _page_counts(database: Path | None) -> tuple[int, int] | None:
    """The store's `page_count` and `freelist_count`, read through a read-only connection; None when it cannot be read."""
    if database is None:
        return None
    try:
        connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True, timeout=0)
        try:
            pages, free = (
                connection.execute(f"PRAGMA {name}").fetchone()[0] for name in ("page_count", "freelist_count")
            )
        finally:
            connection.close()
    except sqlite3.Error:
        return None
    return pages, free


def storage_exposition(*, database: Path | None, archive: Path, board: Path) -> str:
    """`starpulse_storage_bytes` per store: the database file with its WAL and shared memory, the archive and the Board;
    `starpulse_history_wal_bytes`, the database's WAL alone, which `event_log.WAL_SIZE_LIMIT` bounds; and
    `starpulse_history_pages` and `starpulse_history_free_pages`, left out when the store cannot be read."""
    sizes_of = {suffix: _size(Path(f"{database}{suffix}"), True) if database else 0 for suffix in ("", "-wal", "-shm")}
    sizes = {
        "database": sum(sizes_of.values()),
        "archive": _tree_bytes(archive),
        "board": _tree_bytes(board),
    }
    counts = _page_counts(database)
    page_gauges = (
        [
            "# HELP starpulse_history_pages Pages in the history store's file.",
            "# TYPE starpulse_history_pages gauge",
            f"starpulse_history_pages {counts[0]}",
            "# HELP starpulse_history_free_pages Pages in the history store's file that hold no data.",
            "# TYPE starpulse_history_free_pages gauge",
            f"starpulse_history_free_pages {counts[1]}",
        ]
        if counts
        else []
    )
    return "\n".join(
        [
            "# HELP starpulse_storage_bytes Bytes on disk under the server's own database, event archive and Board.",
            "# TYPE starpulse_storage_bytes gauge",
            *(f'starpulse_storage_bytes{{store="{store}"}} {size}' for store, size in sizes.items()),
            "# HELP starpulse_history_wal_bytes Bytes in the history store's write-ahead log.",
            "# TYPE starpulse_history_wal_bytes gauge",
            f"starpulse_history_wal_bytes {sizes_of['-wal']}",
            *page_gauges,
            "",
        ]
    )


class Held[T]:
    """`read`, asked at most once in `span` seconds (`CACHE_S` by default). The first caller waits for the first read,
    and so do callers arriving during it; a later one past the span gets the last value at once while one thread reads
    the next; a `span` of 0 reads for every caller. `current` takes the value and leaves that thread to `refresh_if_due`, so a caller can start it once its
    answer is sent."""

    def __init__(self, read: Callable[[], T], span: float = CACHE_S) -> None:
        self._read, self._span = read, span
        self._held: tuple[float, T] | None = None
        self._lock = threading.Lock()
        self._refreshing = False

    def __call__(self) -> T:
        value = self.current()
        self.refresh_if_due()
        return value

    def current(self) -> T:
        if not self._span:
            return self._read()
        with self._lock:
            if self._held is None:
                value = self._read()
                self._held = (time.monotonic(), value)  # stamped when the read ends
            return self._held[1]

    def refresh_if_due(self) -> None:
        with self._lock:
            if not self._span or self._held is None or self._refreshing or time.monotonic() - self._held[0] < self._span:
                return
            threading.Thread(target=self._refresh, name="storage-metrics", daemon=True).start()
            self._refreshing = True  # only a started thread holds it, and it clears it under this lock

    def _refresh(self) -> None:
        try:
            value = self._read()
            with self._lock:
                self._held = (time.monotonic(), value)  # stamped when the read ends
        finally:
            with self._lock:
                self._refreshing = False



def docs_exposition(board: Path, engine: Engine) -> str:
    """`starpulse_docs` per doc type: the open docs on the Board."""
    return "\n".join(
        [
            "# HELP starpulse_docs Open docs on the Board by type.",
            "# TYPE starpulse_docs gauge",
            *(f'starpulse_docs{{type="{kind}"}} {count}' for kind, count in sorted(native_docs.counts(DocIndex(board, engine)).items())),
            "",
        ]
    )
