"""`starpulse import-milestones`: store the board's milestone files, and list where a file and its record disagree.

    starpulse import-milestones --config starpulse.toml [--check]

Without `--check` it gives every milestone file with no row its row and `milestone-imported` event, then reports as
`--check` does. It prints one JSON line: `imported` (rows added now) and `stored_milestones.compare`'s `files`, `equal`,
`differing` (a milestone to the fields its file and its record disagree on, so a row edited since its import differs) and
`described` (a milestone to the sections its description keeps). The exit code is 0 when every file has an equal record, 1 when one does not, and 2 for a config
that cannot be read or a board that does not assemble. `serve` imports at start, so a file shows as `missing` only until
the next start.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from starpulse.board.adapters import stored_milestones
from starpulse.board.adapters.native import DEFAULT_PATH
from starpulse.runtime.assembly import declared, history_store
from starpulse.runtime.config import ConfigError, discover, load

__all__ = ["main"]


def main(argv: Sequence[str] | None = None) -> int:
    """Import unless `--check`, then report each file whose record differs; 0 when none does."""
    parser = argparse.ArgumentParser(
        prog="starpulse import-milestones", description="store the milestone files with no row, then list the files whose record differs"
    )
    parser.add_argument("--config", type=Path, help="the TOML config the server runs with (default starpulse.toml)")
    parser.add_argument("--check", action="store_true", help="write nothing: only compare each file with its record")
    args = parser.parse_args(argv)
    path = discover(args.config)
    try:
        config = load(path)
    except (ConfigError, OSError, ValueError) as exc:
        parser.error(f"{path}: {exc}")
    base = path.parent if path else Path.cwd()
    try:
        _, machines, *_ = declared(config, base)
    except (OSError, ValueError) as exc:
        parser.error(f"the board does not assemble: {exc}")
    root = base / str(config.board.get("path", DEFAULT_PATH))
    engine = history_store(config, base, machines).engine
    imported = 0 if args.check else stored_milestones.import_files(engine, root)
    report = {"imported": imported, **stored_milestones.compare(engine, root)}
    print(json.dumps(report))
    return 1 if report["differing"] else 0


if __name__ == "__main__":
    sys.exit(main())
