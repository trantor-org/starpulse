"""`starpulse replay --config FILE --task ID | --first N --last M`: fold named Tasks' rows again from their History.

The one repair an operator runs when a Task's row is wrong. No start, deploy, reload or machine activation does it:
a table's shape changes by a migration. It replaces the rows of the Tasks named, or of those with an Event at a position
in `--first` to `--last`, in one write transaction, and touches no other Task, no machine row and no checkpoint. A
running Board writer repaints a replaced row at the Task's next Event or its restart. It prints one JSON line:
`replayed`, the Tasks replaced, and `unreplaced`, the Tasks named that have no History. The exit code is 1 when any is
unreplaced, and 2 for a config that cannot be read or a call naming no Task.
"""

import argparse
import json
import logging
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

from sqlalchemy import Engine

lazy from starpulse.event_log.event_log import store_engine
lazy from starpulse.event_log.opening import database_url
lazy from starpulse.event_log.readmodel import card_fields, rows
lazy from starpulse.event_log.readmodel.fold import Row, fold_into
lazy from starpulse.event_log.store import EventStore
lazy from starpulse.event_log.store.board_tables import TASK_MACHINE
lazy from starpulse.event_log.store.state_rows import state_index
lazy from starpulse.machine_engine.model.state_roles import StateRoles
lazy from starpulse.runtime.assembly import declared
lazy from starpulse.runtime.config import ConfigError, discover, load

__all__ = ["main", "replay"]

BATCH = 500


def main(argv: Sequence[str] | None = None) -> int:
    """Replay the Tasks the call names in the store the config names; 0 once they are all replaced."""
    parser = argparse.ArgumentParser(
        prog="starpulse replay", description="fold named Tasks' rows again from their History"
    )
    parser.add_argument("--config", type=Path, help="the TOML config the server runs with (default starpulse.toml)")
    parser.add_argument("--task", action="append", default=[], help="replay this Task; repeatable")
    parser.add_argument("--first", type=int, help="replay the Tasks with an Event at or after this position")
    parser.add_argument("--last", type=int, help="replay the Tasks with an Event at or before this position")
    args = parser.parse_args(argv)
    if not (args.task or args.first is not None or args.last is not None):
        parser.error("name a Task with --task, or a range with --first and --last")

    logging.basicConfig(level=logging.INFO)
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
    replaced, unreplaced = replay(
        database_url(config.database_url, base), machines, tasks=args.task, first=args.first, last=args.last
    )
    print(json.dumps({"replayed": replaced, "unreplaced": unreplaced}))
    return 1 if unreplaced else 0


def replay(
    url: str,
    machines: Mapping[str, dict],
    *,
    tasks: Sequence[str] = (),
    first: int | None = None,
    last: int | None = None,
) -> tuple[list[str], list[str]]:
    """Replace the row of each Task in `tasks`, and of each with an Event at a position from `first` to `last`, with one
    folded from its whole History; the Tasks replaced, and the Tasks named that have no History."""
    engine = store_engine(url)
    try:
        store = EventStore(engine)
        named = {*tasks, *_ranged(store, first, last)}
        return _rebuilt(engine, store, machines, named), sorted(task for task in named if not store.head("task", task))
    finally:
        engine.dispose()


def _rebuilt(engine: Engine, store: EventStore, drawn: Mapping[str, dict], tasks: Collection[str]) -> list[str]:
    """Replace each named Task's row with one folded from its whole History, reading and saving under the write lock so no
    Event folds between the two; it touches no other Task."""
    held: dict[str, tuple[Row | None, int]] = {}
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        states = state_index(db, TASK_MACHINE)
        for task in tasks:
            fold_into(store.read_in(db, "task", task), held, lambda _: (None, 0), states=states)
        rows.save_all(db, held, replaced=held)
        replaced = [row["id"] if row else stream for stream, (row, _) in held.items()]
        roles = StateRoles.of_drawn(drawn["board"]) if "board" in drawn else None
        card_fields.restate_phase(db, replaced, drawn, roles)
    return sorted(replaced)


def _ranged(store: EventStore, first: int | None, last: int | None) -> set[str]:
    """The Tasks with an Event at a position in `first` to `last`, either end open."""
    if first is None and last is None:
        return set()
    found: set[str] = set()
    position = max((first or 1) - 1, 0)
    while batch := store.read_after("task", position, BATCH):
        for event in batch:
            if last is not None and event.position > last:
                return found
            found.add(event.subject_id)
        position = batch[-1].position
    return found
