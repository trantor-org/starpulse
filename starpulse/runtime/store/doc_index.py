"""`starpulse doc-index`: list where the board's doc files and its `documents` rows disagree, and remove the files no row owns.

    starpulse doc-index --config .starpulse/starpulse.toml [--remove-unowned]

It prints one JSON line: `unindexed` (doc files with no row, so no owner), `missing` (rows with no file) and, with
`--remove-unowned`, `removed` (the unindexed files it deleted). The exit code is 0 when the files and the rows agree, 1 when
they do not, and 2 for a config that cannot be read or a board that does not assemble.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from starpulse.board.adapters.native import doc_import as native_doc_import
from starpulse.board.adapters.native.board import board_folder
from starpulse.board.adapters.native.doc_index import DocIndex
from starpulse.runtime.collaborators.assembly import declared, history_store
from starpulse.runtime.config.loading import ConfigError, discover, load

__all__ = ["main"]


def main(argv: Sequence[str] | None = None) -> int:
    """Report the disagreement, removing the unowned files first when asked; 0 when none is left."""
    parser = argparse.ArgumentParser(
        prog="starpulse doc-index", description="list the doc files with no row and the rows with no file"
    )
    parser.add_argument(
        "--config", type=Path, help="the TOML config the server runs with (default .starpulse/starpulse.toml)"
    )
    parser.add_argument(
        "--remove-unowned", action="store_true", help="delete the doc files that have no row, so no owner"
    )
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
    root = board_folder(config.board, base)
    index = DocIndex(root, history_store(config, base, machines).engine)
    unindexed, missing = native_doc_import.check(root, index)
    removed = unindexed if args.remove_unowned else []
    native_doc_import.remove(root, removed)
    unindexed = [path for path in unindexed if path not in removed]
    print(json.dumps({"unindexed": unindexed, "missing": missing, "removed": removed}))
    return 1 if unindexed or missing else 0


if __name__ == "__main__":
    sys.exit(main())
