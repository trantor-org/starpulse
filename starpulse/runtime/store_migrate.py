"""`starpulse migrate --config FILE`: bring the store the config names to its schema, its one-time imports and summaries.

Opening a store runs none of this (`HistoryStore` refuses one the chain has not reached), so a new or upgraded store is
migrated here before `serve` opens it. Besides the schema and the summaries it moves the operator state once kept in
files (the scheduler switch) into the store, each once: the file is logged as
imported and renamed with `RETIRED_SUFFIX`, so a second run finds the schema at the chain's head and nothing to import.
With `--downgrade REV` it only takes the store back to that revision, for a rollback past a revision that renames or
drops; it assembles no board, since a board this release cannot assemble is itself a reason to roll back.
It prints one JSON line: `store` (the database URL, password hidden). The exit code is 2 for a flag the command does
not allow, a config that cannot be read, or a board the config does not assemble.
"""

import argparse
import json
import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy import Engine

lazy from sqlalchemy.engine import make_url

lazy from starpulse.bridge.intake import Intake
lazy from starpulse.event_log.event_log import EventLog, store_engine
lazy from starpulse.event_log.migrate import downgrade, migrate, pending_marked, revision
lazy from starpulse.event_log.migrate import settled as at_head
lazy from starpulse.event_log.migration_steps import migrate as run_steps
lazy from starpulse.event_log.opening import database_url
lazy from starpulse.event_log.readmodel.lost_criteria import restore as restore_criteria
lazy from starpulse.event_log.readmodel.lost_criteria import restored as criteria_restored
lazy from starpulse.event_log.readmodel.read_model import ReadModel
lazy from starpulse.event_log.store import EventStore
lazy from starpulse.event_log.table_registry import clear_stamp, is_stamped, stamp_of, write_stamp
lazy from starpulse.github.adapters.outbound.kv_cursors import KvCursors
lazy from starpulse.pulls.adapters.inbound.github_intake import consumer_types, external_types
lazy from starpulse.runtime import buckets
lazy from starpulse.runtime.assembly import declared
lazy from starpulse.runtime.config import ConfigError, discover, load
lazy from starpulse.runtime.github_cutover import BEFORE_DROP, cut_over, holds_rows
lazy from starpulse.runtime.nats_server import DEFAULT_STORE, reachable
lazy from starpulse.scheduler.model import toggle

__all__ = ["RETIRED_SUFFIX", "main", "maintain", "settled"]

logger = logging.getLogger(__name__)

#: What an imported file is renamed to, so the value it held can still be read by hand.
RETIRED_SUFFIX = ".imported"
#: How long a migrate waits on the live server's write lock, in seconds: far past the server's own 30 s wait, as a
#: refold that gave up mid-release left the store at a revision the live release lacked (2026-11-28). The release's
#: migrate budget bounds the whole run.
_BUSY_TIMEOUT = 600.0
#: The stamp family recording the schema revision whose refold finished, so a migrate that committed a revision and then
#: failed or died is found by `settled` and finished by the next one.
_REFOLD = "refold"


def main(argv: Sequence[str] | None = None) -> int:
    """Migrate the store the config names, import its old files and build its summaries; 0 once it is at the head.

    With `--check` it migrates nothing, prints the `renames_or_drops`
    revisions a migrate would run, and exits 0 when `settled`, else 1. With `--downgrade` it takes the store back to
    that revision instead, and raises, the store unchanged, when a revision cannot go back.
    """
    parser = argparse.ArgumentParser(prog="starpulse migrate", description="bring the store to its current schema")
    parser.add_argument("--config", type=Path, help="the TOML config the server runs with (default starpulse.toml)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="migrate nothing: exit 0 when the store needs no migrate, else 1"
    )
    mode.add_argument("--downgrade", metavar="REV", help="take the store back to revision REV, for a rollback")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO)
    path = discover(args.config)
    try:
        config = load(path)
    except (ConfigError, OSError, ValueError) as exc:
        parser.error(f"{path}: {exc}")
    base = path.parent if path else Path.cwd()
    url = database_url(config.database_url, base)
    shown = make_url(url).render_as_string(hide_password=True)
    if args.downgrade:
        _take_back(url, args.downgrade)
        print(json.dumps({"store": shown, "revision": args.downgrade}))
        return 0
    try:
        declared(config, base)
    except (OSError, ValueError) as exc:
        parser.error(f"the board does not assemble: {exc}")
    if args.check:
        done = settled(url)
        print(json.dumps({"store": shown, "settled": done, "renames_or_drops": _pending_renames(url)}))
        return 0 if done else 1
    maintain(
        url,
        base=base,
        state_dir=config.scheduler.state_dir,
        board_name=config.bridge.board,
        fold=True,
        cutover=lambda engine: _cut_over(engine, config, base),
    )
    print(json.dumps({"store": shown}))
    return 0


def _pending_renames(url: str) -> list[str]:
    engine = store_engine(url)
    try:
        return pending_marked(engine)
    finally:
        engine.dispose()


def _take_back(url: str, to: str) -> None:
    engine = store_engine(url, busy_timeout=_BUSY_TIMEOUT)
    try:
        downgrade(engine, to)
    finally:
        engine.dispose()


def settled(url: str) -> bool:
    """Whether `maintain` has nothing to change: the store is at the chain's head, the refold of the head revision finished and the lost criteria are restored. It writes
    nothing, and reads no stamp of a store behind the head, which may hold none of the tables."""
    engine = store_engine(url)
    try:
        return at_head(engine) and _refolded(engine) and criteria_restored(engine)
    finally:
        engine.dispose()


def maintain(
    url: str,
    *,
    base: Path | None = None,
    state_dir: str | None = None,
    board_name: str | None = None,
    fold: bool = False,
    cutover: Callable[[Engine], None] | None = None,
) -> None:
    """The work `HistoryStore` used to do on every open: the schema.

    With `board_name` (the config's `[bridge] board`) a Task stream with no UUID takes the v5 of it and its key; a store holding one is refused without it.

    With `cutover` (the `starpulse migrate` run) it runs that first, on the store as it is: the GitHub cutover reads the inbox
    tables the migration then drops.

    With a `base` (the config's directory) it also imports the operator files found there, and in `state_dir` under it.
    With `fold` (the `starpulse migrate` run) it runs the migration steps over the open Tasks (and gives an archived
    `kind-decide` Task its kind), each Event folding onto its row as it is appended, and once per store gives back the
    criteria revision 0113 deleted (`readmodel.lost_criteria`). It never rebuilds a row: a table's shape changes by
    a migration, and `starpulse replay` repairs a named Task.
    """
    engine = store_engine(url, busy_timeout=_BUSY_TIMEOUT)
    try:
        if cutover:
            migrate(engine, board_name, through=BEFORE_DROP)  # the inbox at the shape the cutover reads, then drained
            cutover(engine)
        migrate(engine, board_name)
        log = EventLog(url, engine=engine)  # opened after the migration: an unmigrated store refuses its events
        if fold:
            report = run_steps(EventStore(engine), ReadModel(engine).unarchived_uuids())
            logger.info(
                "migrate: the steps appended %d events; %d open tasks stay legacy", report.appended, len(report.legacy)
            )
            if report.legacy:
                logger.warning("migrate: open tasks left legacy: %s", ", ".join(report.legacy))
            logger.info(
                "migrate: gave %d tasks back the criteria their History records",
                restore_criteria(engine),
            )
            _record_refold(engine)
        if base is not None:
            import_files(log, base, base / (state_dir or ""))
    finally:
        engine.dispose()


def _refolded(engine: Engine) -> bool:
    with engine.connect() as db:
        return is_stamped(db, _REFOLD, stamp_of(revision(engine)))


def _record_refold(engine: Engine) -> None:
    stamp = stamp_of(revision(engine))
    with engine.begin() as db:
        clear_stamp(db, _REFOLD)
        write_stamp(db, _REFOLD, stamp)


def import_files(log: EventLog, base: Path, state_dir: Path) -> None:
    """Move the files that held operator state before it lived in the store into it, each once, then retire them.

    A setting a store already holds wins over its file; the file is retired either way, so an old one cannot come back
    after a reset.
    """

    _import_setting(log, toggle.KEY, state_dir / toggle.TOGGLE_FILE, "enabled")


def _cut_over(engine: Engine, config: Any, base: Path) -> None:
    """Move what the GitHub inbox holds to the stream and the bucket, then drop its tables (`github_cutover`), with the
    NATS server `serve` runs, or one started here for the run when none answers. A store whose inbox holds no row needs
    neither: the migration drops its tables."""
    if not holds_rows(engine):
        return
    store = Path(config.bridge.store_dir) if config.bridge.store_dir else base / DEFAULT_STORE
    reads = bool(config.github and config.github.reconcile_token_env)
    with reachable(config.bridge.port, store):
        stream = Intake(buckets.url(config))
        bucket = buckets.github_reads(config)
        try:
            cut_over(
                engine,
                stream,
                KvCursors(bucket),
                {**consumer_types(reads), **external_types(config.github.external_consumers if config.github else ())},
            )
        finally:
            bucket.close()


def _import_setting(log: EventLog, key: str, file: Path, field: str) -> None:
    try:
        text = file.read_text()
        written = file.stat().st_mtime
    except FileNotFoundError:
        return
    try:
        value: Any = json.loads(text)[field]
    except ValueError, KeyError, TypeError:
        value = None
    if value is not None and log.setting(key) is None:
        log.set_setting(key, value, updated_at=written)
        logger.info("migrate: imported %s from %s", key, file)
    _retire(file)


def _retire(file: Path) -> None:
    try:
        file.replace(file.with_name(file.name + RETIRED_SUFFIX))
    except OSError as exc:
        logger.warning("migrate: retiring %s failed: %s", file, exc)
