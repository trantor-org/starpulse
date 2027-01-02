"""`starpulse prune`: one pass of the retention prune, which deletes each task Done 30 days ago with every row naming it,
each pull request closed that long ago and each milestone closed or archived that long ago that holds no task and that
no unmet wait names, and prints
`prune: N tasks and pull requests`, then `; milestones m-1, m-2` naming each milestone it deleted."""

import argparse
import sys
from pathlib import Path

lazy from starpulse.event_log.database.opening import open_event_log
lazy from starpulse.event_log.writer import client
lazy from starpulse.runtime.collaborators.assembly import prune_done
lazy from starpulse.runtime.config.loading import discover, load

__all__ = ["main"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="starpulse prune", description=__doc__)
    parser.add_argument("--config", type=Path, help="the starpulse.toml, as `serve` reads it")
    args = parser.parse_args(argv)
    client.route_to_writer()  # it runs beside `serve`, whose writer then makes its deletes
    try:
        path = discover(args.config)
        config = load(path)
        log = open_event_log(config.database_url, path)
    except (OSError, ValueError) as exc:
        print(f"prune: config unreadable: {exc}", file=sys.stderr)
        return 1
    base = path.parent if path else Path.cwd()
    pruned, milestones = prune_done(log, config, base)
    named = f"; milestones {', '.join(milestones)}" if milestones else ""
    print(f"prune: {pruned} tasks and pull requests{named}")
    return 0
