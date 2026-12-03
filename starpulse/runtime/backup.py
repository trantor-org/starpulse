"""`starpulse backup --to <dir> --accept-wal-cost [--keep N]`: a verified, vacuumed copy of the history store, written into `--to`.

`VACUUM INTO` writes the copy under a read lock held only for the copy, so the WAL-mode store keeps serving. The copy
is proven with `PRAGMA integrity_check` before it counts, and only the newest `--keep` copies stay in the directory.
On the live store the copy takes 9 to 30 minutes and pins the WAL checkpoint, so a run needs `--accept-wal-cost`.
A store that is not SQLite exits 2: its own backup tool owns that. The summary is one JSON line on stdout.
"""

import argparse
import fcntl
import json
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from starpulse.runtime.config import discover, load
from starpulse.event_log.opening import database_url

PREFIX = "starpulse-"
SUFFIX = ".db"
BUSY_TIMEOUT_S = 30


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def snapshot(db: Path, out: Path) -> None:
    """Write a verified copy of `db` at `out`, or raise leaving nothing at `out`.

    The copy is vacuumed and checked beside the store, then copied to `out` in one sequential write: on a network
    share, `integrity_check`'s reads of the copy outlasted the job's timeout. One run holds the store's backup lock, so
    an overlapping run raises `OSError` at once rather than delete the staged copy under it; a killed run's lock dies
    with it.
    """
    staged = db.with_name(f".{db.name}.backup")
    partial = out.with_name(f".{out.name}.partial")
    with db.with_name(f".{db.name}.backup.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise OSError(f"another backup of {db} is running") from None
        try:
            staged.unlink(missing_ok=True)  # VACUUM INTO refuses to overwrite
            source = sqlite3.connect(f"file:{quote(str(db))}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_S)
            try:
                source.execute("VACUUM INTO ?", (str(staged),))
            finally:
                source.close()
            # A corrupt file that exists reads as success; prove the copy before it counts.
            with closing(sqlite3.connect(staged)) as check:
                verdict = check.execute("PRAGMA integrity_check").fetchone()[0]
            if verdict != "ok":
                raise sqlite3.DatabaseError(f"integrity_check failed on the copy: {verdict}")
            shutil.copyfile(staged, partial)
            partial.replace(out)
        finally:
            staged.unlink(missing_ok=True)
            partial.unlink(missing_ok=True)


def prune(dest: Path, keep: int) -> None:
    """Delete all but the newest `keep` copies, and each partial copy a killed run left. The names sort by time."""
    for old in [*sorted(dest.glob(f"{PREFIX}*{SUFFIX}"))[:-keep], *dest.glob(f".{PREFIX}*{SUFFIX}.partial")]:
        old.unlink()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="starpulse backup", description=__doc__)
    p.add_argument("--to", type=Path, required=True, help="directory the copies are written to")
    p.add_argument("--keep", type=positive_int, default=14, help="copies kept in --to, the newest (default 14)")
    p.add_argument(
        "--accept-wal-cost",
        action="store_true",
        help="required: the copy of the live store holds a read lock for 9-30 minutes, the WAL grows and board writes slow",
    )
    p.add_argument("--config", type=Path, help="the starpulse.toml that names the store, as `serve` reads it")
    args = p.parse_args(argv)
    if not args.accept_wal_cost:
        print(
            "backup: on the live store this holds a read lock for 9-30 minutes, the WAL grows about 1.4 MB/s and "
            "StarPulse History WAL Over Bound fires; prefer the newest snapshot, or pass --accept-wal-cost",
            file=sys.stderr,
        )
        return 2

    try:
        path = discover(args.config)
        url = database_url(load(path).database_url, path.parent if path else Path.cwd())
    except (OSError, ValueError) as exc:
        print(f"backup: config unreadable: {exc}", file=sys.stderr)
        return 1
    if not url.startswith("sqlite:///"):
        print("backup: the store is not SQLite; use your database's own backup", file=sys.stderr)
        return 2

    args.to.mkdir(parents=True, exist_ok=True)
    out = args.to / f"{PREFIX}{time.strftime('%Y%m%dT%H%M%S')}{SUFFIX}"
    try:
        snapshot(Path(url.removeprefix("sqlite:///")), out)
    except (OSError, sqlite3.Error) as exc:
        print(f"backup failed: {exc}", file=sys.stderr)
        return 1
    prune(args.to, args.keep)
    kept = len(list(args.to.glob(f"{PREFIX}*{SUFFIX}")))
    print(json.dumps({"copy": str(out), "integrity": "ok", "kept": kept}))
    return 0
