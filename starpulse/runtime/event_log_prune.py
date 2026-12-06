"""`starpulse event-log prune`: one pass of the retention prune, which archives each event-log row and untasked machine
event older than `event_log_retention_days`, and each Done Task's machine event, under `event_log_archive_dir` before it
deletes it, and prints `event-log prune: N rows`."""

import argparse
import sys
from pathlib import Path

lazy from starpulse.event_log.opening import open_event_log
lazy from starpulse.runtime.assembly import prune_event_log
lazy from starpulse.runtime.config import discover, load

__all__ = ["main"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="starpulse event-log", description=__doc__)
    parser.add_argument("action", choices=["prune"])
    parser.add_argument("--config", type=Path, help="the starpulse.toml, as `serve` reads it")
    args = parser.parse_args(argv)
    try:
        path = discover(args.config)
        config = load(path)
        log = open_event_log(config.database_url, path)
    except (OSError, ValueError) as exc:
        print(f"event-log: config unreadable: {exc}", file=sys.stderr)
        return 1
    base = path.parent if path else Path.cwd()
    print(f"event-log prune: {prune_event_log(log, config, base)} rows")
    return 0
