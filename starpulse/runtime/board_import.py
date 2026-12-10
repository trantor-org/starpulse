"""`starpulse import-board`: import the board and its recorded runs as Events, then verify every Task by replay.

    starpulse import-board --config starpulse.toml

Each Task the store's lane history names becomes `TaskImported` of the board's record, its lane changes imported
`Transitioned` Events (`starpulse.board.adapters.board_import`). Run entries reach their streams through the `run-streams` reader, so none is imported here.
It prints one JSON line, the verification report: `tasks`, `imported`, `equal`, `differing` (task to the fields whose
replay differs), `gaps` (tasks whose lane history ends elsewhere than the board does, imported as the board shows them),
`reconciled` (tasks whose History fell behind their file, given one `FieldsEdited` that catches it up), `refused`
(tasks whose record holds an unknown field or a wrong-typed one, with why, imported not at all),
`runs`, `runs_imported` and `verified`. The exit code is 0 when every Task replays to its record, 1 when one does not or is refused,
and 2 for a config that cannot be read or a board that does not assemble. A second run imports nothing and verifies again.
`--dry-run` imports into a scratch store and leaves the real one untouched. Stop `serve` first for a real run.
"""

import argparse
import dataclasses
import json
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from starpulse.board.adapters.board_import import import_board
from starpulse.board.adapters.native import _record_of
from starpulse.board.adapters.native_scan import _FOLDERS
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.store import EventStore
from starpulse.runs.application.commands.run_streams import RunStreams
from starpulse.runtime.assembly import declared, history_store
from starpulse.runtime.config import ConfigError, discover, load

__all__ = ["main"]


def main(argv: Sequence[str] | None = None) -> int:
    """Import and verify; 0 when every Task replays to its record, 1 otherwise."""
    parser = argparse.ArgumentParser(
        prog="starpulse import-board", description="import the board and its recorded runs, verified by replay"
    )
    parser.add_argument("--config", type=Path, help="the TOML config the server runs with (default starpulse.toml)")
    parser.add_argument(
        "--dry-run", action="store_true", help="import into a scratch store and report, leaving the real one as it is"
    )
    args = parser.parse_args(argv)
    path = discover(args.config)
    try:
        config = load(path)
    except (ConfigError, OSError, ValueError) as exc:
        parser.error(f"{path}: {exc}")
    base = path.parent if path else Path.cwd()
    try:
        board, machines, *_ = declared(config, base)
    except (OSError, ValueError) as exc:
        parser.error(f"the board does not assemble: {exc}")
    history = history_store(config, base, machines)
    lanes = history.lane_entries()
    filed = {(record["id"] or path.stem).lower(): record for path, record in _scanned(Path(board.source))}
    records = {task: filed[task.lower()] for task in dict.fromkeys(lane[1] for lane in lanes) if task.lower() in filed}
    runs: list[
        tuple[str, dict]
    ] = []  # a run entry reaches its stream through the `run-streams` reader, not this import
    if args.dry_run:
        with tempfile.TemporaryDirectory() as scratch:
            store = EventStore(EventLog(f"sqlite:///{Path(scratch) / 'events.sqlite'}").engine)
            report = import_board(store, records, lanes, runs, RunStreams(store).record)
    else:
        live = EventStore(history.engine)
        report = import_board(live, records, lanes, runs, RunStreams(live).record)
    print(json.dumps({**dataclasses.asdict(report), "verified": report.ok}))
    return 0 if report.ok else 1


def _scanned(root: Path) -> Iterator[tuple[Path, Mapping[str, Any]]]:
    """Every open, completed and archived task file under `root` with its record."""
    for folder, _ in _FOLDERS:
        for path in sorted((root / folder).glob("*.md")):
            yield path, _record_of(path.read_text())


if __name__ == "__main__":
    sys.exit(main())
