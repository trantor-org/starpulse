"""`starpulse backup --to <dir> --accept-wal-cost [--keep N]`: a verified, vacuumed copy of the history store, written into `--to`.

The read lock on the WAL-mode store is held only while its file and `-wal` are copied raw; `VACUUM INTO` runs on that
copy. The vacuumed copy is proven with `PRAGMA integrity_check` before it counts, and only the newest `--keep` copies
stay in the directory. The lock pins the WAL checkpoint, so a run needs `--accept-wal-cost`; its length is logged.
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

from starpulse.event_log.database.location import sqlite_file
from starpulse.event_log.database.opening import database_url
from starpulse.runtime.config.loading import discover, load

PREFIX = "starpulse-"
SUFFIX = ".db"
BUSY_TIMEOUT_S = 30


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def snapshot(db: Path, out: Path) -> float:
    """Write a verified copy of `db` at `out`, or raise leaving nothing at `out`. Returns the read lock's seconds.

    A read transaction is held only while the store file and its `-wal` are copied beside the store; `VACUUM INTO` and
    `integrity_check` then run on that raw copy, so the live store is not read at random for minutes. The vacuumed
    copy is copied to `out` in one sequential write: on a network share, `integrity_check`'s reads outlasted the job's
    timeout. One run holds the store's backup lock, so an overlapping run raises `OSError` at once rather than delete
    the staged copy under it; a killed run's lock dies with it.
    """
    raw = db.with_name(f".{db.name}.raw")
    raw_files = [raw, *(raw.with_name(f"{raw.name}{suffix}") for suffix in ("-wal", "-shm"))]
    staged = db.with_name(f".{db.name}.backup")
    partial = out.with_name(f".{out.name}.partial")
    with db.with_name(f".{db.name}.backup.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise OSError(f"another backup of {db} is running") from None
        try:
            for stale in (staged, *raw_files):
                stale.unlink(missing_ok=True)  # VACUUM INTO refuses to overwrite
            source = sqlite3.connect(f"file:{quote(str(db))}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_S)
            try:
                source.execute("BEGIN")
                source.execute("SELECT count(*) FROM sqlite_master").fetchone()  # takes the read mark
                locked = time.monotonic()
                shutil.copyfile(db, raw)
                wal = db.with_name(f"{db.name}-wal")
                if wal.exists():
                    shutil.copyfile(wal, raw_files[1])
                lock_s = time.monotonic() - locked
            finally:
                source.close()
            with closing(sqlite3.connect(raw)) as copy:
                copy.execute("VACUUM INTO ?", (str(staged),))
            for stale in raw_files:
                stale.unlink(missing_ok=True)
            # A corrupt file that exists reads as success; prove the copy before it counts.
            with closing(sqlite3.connect(staged)) as check:
                verdict = check.execute("PRAGMA integrity_check").fetchone()[0]
            if verdict != "ok":
                raise sqlite3.DatabaseError(f"integrity_check failed on the copy: {verdict}")
            shutil.copyfile(staged, partial)
            partial.replace(out)
            return lock_s
        finally:
            for stale in (staged, partial, *raw_files):
                stale.unlink(missing_ok=True)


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
        help="required: the raw copy of the live store holds a read lock while the WAL grows and board writes slow",
    )
    p.add_argument("--config", type=Path, help="the starpulse.toml that names the store, as `serve` reads it")
    args = p.parse_args(argv)
    if not args.accept_wal_cost:
        print(
            "backup: on the live store this holds a read lock while the file is copied, the WAL grows about 1.4 MB/s and "
            "StarPulse History WAL Over Bound fires; prefer the newest snapshot, or pass --accept-wal-cost",
            file=sys.stderr,
        )
        return 2

    try:
        path = discover(args.config)
        url = database_url(load(path, adapters=False).database_url, path.parent if path else Path.cwd())
    except (OSError, ValueError) as exc:
        print(f"backup: config unreadable: {exc}", file=sys.stderr)
        return 1
    try:
        db = sqlite_file(url)
    except ValueError:
        print("backup: the store is not SQLite; use your database's own backup", file=sys.stderr)
        return 2

    args.to.mkdir(parents=True, exist_ok=True)
    out = args.to / f"{PREFIX}{time.strftime('%Y%m%dT%H%M%S')}{SUFFIX}"
    try:
        lock_s = snapshot(db, out)
    except (OSError, sqlite3.Error) as exc:
        print(f"backup failed: {exc}", file=sys.stderr)
        return 1
    prune(args.to, args.keep)
    kept = len(list(args.to.glob(f"{PREFIX}*{SUFFIX}")))
    print(f"backup: read lock held {lock_s:.1f} s", file=sys.stderr)
    print(json.dumps({"copy": str(out), "integrity": "ok", "kept": kept}))
    return 0
