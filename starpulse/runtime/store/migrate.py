"""`starpulse migrate --config FILE`: bring the store the config names to its schema, its one-time imports and summaries.

Opening a store runs none of this (`HistoryStore` refuses one the chain has not reached), so a new or upgraded store is
migrated here before `serve` opens it. Besides the schema and the summaries it moves the operator state once kept in
files (the scheduler switch) into the store, each once: the file is logged as
imported and renamed with `RETIRED_SUFFIX`, so a second run finds the schema at the chain's head and nothing to import.
It then saves the Star Map geometry the store lacks for the config's machines and this release's layout code, so no start
works it out; `--check` finds a store lacking it unsettled.
With `--downgrade REV` it only takes the store back to that revision, for a rollback past a revision that renames or
drops; it assembles no board, since a board this release cannot assemble is itself a reason to roll back.
With `--revision` it reads the store's schema revision and nothing else: no board assembled, nothing migrated or
created; `revision` is null for a store that is missing or was never migrated.
It prints one JSON line: `store` (the database URL, password hidden). The exit code is 2 for a flag the command does
not allow, a config that cannot be read, a board the config does not assemble, or a `--check` that fails to answer.
"""

import argparse
import json
import logging
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

lazy from sqlalchemy import Engine
lazy from sqlalchemy.engine import make_url

lazy from starpulse.board.adapters import policy_store
lazy from starpulse.event_log.database.migrate import downgrade, migrate, pending_marked, revision
lazy from starpulse.event_log.database.migrate import settled as at_head
lazy from starpulse.event_log.database.opening import database_url
lazy from starpulse.event_log.log.event_log import EventLog, read_only_engine, store_engine
lazy from starpulse.event_log.schema.stamps import utc
lazy from starpulse.runtime.collaborators.assembly import declared
lazy from starpulse.runtime.config.loading import ConfigError, discover, load
lazy from starpulse.runtime.store.geometry import laid_out, lay_out
lazy from starpulse.scheduler.model import toggle

__all__ = ["RETIRED_SUFFIX", "main", "maintain", "settled"]

logger = logging.getLogger(__name__)

#: What an imported file is renamed to, so the value it held can still be read by hand.
RETIRED_SUFFIX = ".imported"
#: How long a migrate waits on the live server's write lock, in seconds: far past the server's own 30 s wait, as a
#: refold that gave up mid-release left the store at a revision the live release lacked (2026-11-28). The release's
#: migrate budget bounds the whole run.
_BUSY_TIMEOUT = 600.0


def main(argv: Sequence[str] | None = None) -> int:
    """Migrate the store the config names, import its old files and build its summaries; 0 once it is at the head.

    With `--check` it migrates nothing, prints the `renames_or_drops`
    revisions a migrate would run, and exits 0 when `settled`, else 1. With `--downgrade` it takes the store back to
    that revision instead, and raises, the store unchanged, when a revision cannot go back.
    """
    parser = argparse.ArgumentParser(prog="starpulse migrate", description="bring the store to its current schema")
    parser.add_argument(
        "--config", type=Path, help="the TOML config the server runs with (default .starpulse/starpulse.toml)"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="migrate nothing: exit 0 when the store needs no migrate, else 1"
    )
    mode.add_argument("--revision", action="store_true", help="print the store's schema revision, null if unmigrated")
    mode.add_argument("--downgrade", metavar="REV", help="take the store back to revision REV, for a rollback")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO)
    try:
        return _run(args, parser)
    except Exception as exc:
        if not args.check:
            raise
        parser.error(f"the check did not answer: {exc!r}")  # exit 1 is a check's "unsettled"


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    path = discover(args.config)
    try:
        config = load(path)
    except (ConfigError, OSError, ValueError) as exc:
        parser.error(f"{path}: {exc}")
    base = path.parent if path else Path.cwd()
    url = database_url(config.database_url, base)
    shown = make_url(url).render_as_string(hide_password=True)
    if args.revision:
        print(json.dumps({"store": shown, "revision": recorded(url)}))
        return 0
    if args.downgrade:
        _with_store(url, partial(downgrade, to=args.downgrade), busy_timeout=_BUSY_TIMEOUT)
        print(json.dumps({"store": shown, "revision": args.downgrade}))
        return 0
    try:
        stored = recorded(url) is not None and settled(url)
        # a store behind head is assembled from the Board file alone, which an install holding its board may not have
        board_file = config.board.get("machine")
        lacks_file = board_file is not None and not (base / str(board_file)).exists()
        if stored or not (lacks_file and policy_store.active_board(url) is not None):
            declared(config, base, stored=stored)
    except (OSError, ValueError) as exc:
        parser.error(f"the board does not assemble: {exc}")
    if args.check:
        done = settled(url) and _with_store(url, partial(laid_out, config, base))
        print(json.dumps({"store": shown, "settled": done, "renames_or_drops": _with_store(url, pending_marked)}))
        return 0 if done else 1
    maintain(url, base=base, source_rules=config.source_rules)
    _with_store(url, partial(lay_out, config, base), busy_timeout=_BUSY_TIMEOUT)
    print(json.dumps({"store": shown}))
    return 0


def _with_store[T](url: str, use: Callable[[Engine], T], **opened: float) -> T:
    engine = store_engine(url, **opened)
    try:
        return use(engine)
    finally:
        engine.dispose()


def recorded(url: str) -> str | None:
    """The revision the store at `url` records, None when it is missing or never migrated. It writes nothing."""
    database = make_url(url).database
    if not database or not Path(database).is_file():
        return None
    engine = read_only_engine(url)
    try:
        return revision(engine) or None
    finally:
        engine.dispose()


def settled(url: str) -> bool:
    """Whether `maintain` has nothing to change: the store is at the chain's head. It writes nothing."""
    return _with_store(url, at_head)


def maintain(url: str, *, base: Path | None = None, source_rules: Sequence[tuple[str, str, str]] = ()) -> None:
    """The work `HistoryStore` used to do on every open: the schema.

    With a `base` (the config's directory) it also imports the operator files found there. `source_rules` is the
    config's `[store] source_rules`.
    It never rebuilds a row: a table's shape changes by a migration.
    """
    engine = store_engine(url, busy_timeout=_BUSY_TIMEOUT)
    try:
        migrate(engine, source_rules=source_rules)
        log = EventLog(url, engine=engine)  # opened after the migration: an unmigrated store refuses its events
        if base is not None:
            import_files(log, base)
    finally:
        engine.dispose()


def import_files(log: EventLog, base: Path) -> None:
    """Move the files that held operator state before it lived in the store into it, each once, then retire them.

    A setting a store already holds wins over its file; the file is retired either way, so an old one cannot come back
    after a reset.
    """

    _import_toggle(log, base / toggle.TOGGLE_FILE)


def _import_toggle(log: EventLog, file: Path) -> None:
    try:
        text = file.read_text()
        written = file.stat().st_mtime
    except FileNotFoundError:
        return
    try:
        value: Any = json.loads(text)["enabled"]
    except ValueError, KeyError, TypeError:
        value = None
    if isinstance(value, bool) and log.scheduler_settings().enabled_on is None:
        log.put_scheduler_settings(enabled=value, enabled_on=utc(written))
        logger.info("migrate: imported the scheduler switch from %s", file)
    _retire(file)


def _retire(file: Path) -> None:
    try:
        file.replace(file.with_name(file.name + RETIRED_SUFFIX))
    except OSError as exc:
        logger.warning("migrate: retiring %s failed: %s", file, exc)
