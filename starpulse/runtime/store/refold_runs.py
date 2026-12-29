"""`starpulse refold-runs`: delete the Run read model's rows and fold them again from the Run History alone, which reads no
event stream, and print `refold-runs: N rows from M events`. Stop `serve` first."""

import argparse
import sys
from pathlib import Path

lazy from starpulse.event_log.database.opening import open_event_log
lazy from starpulse.runs.adapters.outbound.run_history import refold
lazy from starpulse.runtime.config.loading import discover, load

__all__ = ["main"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="starpulse refold-runs", description=__doc__)
    parser.add_argument("--config", type=Path, help="the starpulse.toml, as `serve` reads it")
    args = parser.parse_args(argv)
    try:
        path = discover(args.config)
        config = load(path)
        log = open_event_log(config.database_url, path)
    except (OSError, ValueError) as exc:
        print(f"refold-runs: config unreadable: {exc}", file=sys.stderr)
        return 1
    with log.engine.begin() as db:
        rows, events = refold(db)
    print(f"refold-runs: {rows} rows from {events} events")
    return 0
