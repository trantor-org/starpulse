"""`starpulse compact`: `VACUUM` the history store when more than 20% of its pages are free and the disk can hold the rebuild.

The store keeps `auto_vacuum` at 0, so free pages from bulk deletes return to disk only through a full `VACUUM`. That
rewrites the whole file under a write lock that stalls every store writer for minutes, so the verb skips, and says why,
at or below 20% free pages or when free disk is under twice the store's size. A `VACUUM` that fails, or an
`integrity_check` after it that is not `ok`, exits 1. The summary is one JSON line on stdout. A store that is not
SQLite exits 2.
"""

import argparse
import json
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from starpulse.event_log.opening import database_url
from starpulse.runtime.backup import BUSY_TIMEOUT_S
from starpulse.runtime.config import discover, load

FREE_RATIO = 0.20
COMPACT_REQUESTED = "compact-requested"
DISK_FACTOR = 2


def _requested(conn: sqlite3.Connection) -> bool:
    """Whether a migration asked for a rebuild whatever the free ratio (the GitHub cutover dropped its inbox)."""
    try:
        return conn.execute("SELECT 1 FROM checkpoints WHERE name = ?", (COMPACT_REQUESTED,)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


def compact(db: Path) -> dict[str, object]:
    """Vacuum `db` if its free pages and the disk allow, and return the summary; raise `sqlite3.Error` on a failure."""
    with closing(sqlite3.connect(f"file:{quote(str(db))}?mode=rw", uri=True, timeout=BUSY_TIMEOUT_S)) as conn:
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
        free = conn.execute("PRAGMA freelist_count").fetchone()[0]
        size = pages * conn.execute("PRAGMA page_size").fetchone()[0]
        summary: dict[str, object] = {"pages": pages, "free_pages_before": free, "bytes": size}
        requested = _requested(conn)
        if free <= pages * FREE_RATIO and not requested:
            return summary | {"action": "skipped", "reason": f"{free} of {pages} pages free, at most {FREE_RATIO:.0%}"}
        room = shutil.disk_usage(db.parent).free
        if room < DISK_FACTOR * size:
            return summary | {
                "action": "skipped",
                "reason": f"{room} bytes free disk, under {DISK_FACTOR}x the {size}-byte store",
            }
        started = time.monotonic()
        conn.execute("VACUUM")
        held = time.monotonic() - started
        verdict = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if verdict != "ok":
            raise sqlite3.DatabaseError(f"integrity_check failed after VACUUM: {verdict}")
        if requested:
            conn.execute("DELETE FROM checkpoints WHERE name = ?", (COMPACT_REQUESTED,))
            conn.commit()
        return summary | {
            "action": "vacuumed",
            "free_pages_after": conn.execute("PRAGMA freelist_count").fetchone()[0],
            "write_lock_s": round(held, 1),
        }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="starpulse compact", description=__doc__)
    p.add_argument("--config", type=Path, help="the starpulse.toml that names the store, as `serve` reads it")
    args = p.parse_args(argv)
    try:
        path = discover(args.config)
        url = database_url(load(path).database_url, path.parent if path else Path.cwd())
    except (OSError, ValueError) as exc:
        print(f"compact: config unreadable: {exc}", file=sys.stderr)
        return 1
    if not url.startswith("sqlite:///"):
        print("compact: the store is not SQLite; use your database's own compaction", file=sys.stderr)
        return 2
    try:
        summary = compact(Path(url.removeprefix("sqlite:///")))
    except sqlite3.Error as exc:
        print(f"compact failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary))
    return 0
