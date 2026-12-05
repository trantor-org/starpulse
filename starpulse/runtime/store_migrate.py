"""`starpulse migrate --config FILE`: bring the store the config names to its schema, its one-time imports and summaries.

Opening a store runs none of this (`HistoryStore` refuses one the chain has not reached), so a new or upgraded store is
migrated here before `serve` opens it. Besides the schema and the summaries it moves the operator state once kept in
files (the scheduler switch, the run ledger) into the store, each once: the file is logged as
imported and renamed with `RETIRED_SUFFIX`, so a second run finds the schema at the chain's head and nothing to import.
With `--downgrade REV` it only takes the store back to that revision, for a rollback past a revision that renames or
drops; it assembles no board, since a board this release cannot assemble is itself a reason to roll back.
It prints one JSON line: `store` (the database URL, password hidden). The exit code is 2 for a flag the command does
not allow, a config that cannot be read, a board the config does not assemble, or a policy chain that still names the
prefixed version table.
"""

import argparse
import glob
import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy import Engine

    from starpulse.contracts.adapters import TaskKeys
lazy from sqlalchemy import bindparam, insert, select
lazy from sqlalchemy.engine import make_url

lazy from starpulse.board.adapters.search import SearchIndex
lazy from starpulse.event_log.event_log import EventLog, store_engine
lazy from starpulse.event_log.migrate import downgrade, migrate, pending_marked, revision, settled as at_head
lazy from starpulse.event_log.migration_steps import STEPS
lazy from starpulse.event_log.migration_steps import migrate as run_steps
lazy from starpulse.event_log.opening import database_url
lazy from starpulse.event_log.readmodel import task_uuid
lazy from starpulse.event_log.readmodel.lost_criteria import restore as restore_criteria
lazy from starpulse.event_log.readmodel.lost_criteria import restored as criteria_restored
lazy from starpulse.event_log.readmodel.projector import Projector
lazy from starpulse.event_log.readmodel.read_model import ReadModel
lazy from starpulse.event_log.readmodel.snapshot_store import build as build_snapshots
lazy from starpulse.event_log.readmodel.snapshot_store import built as snapshots_built
lazy from starpulse.event_log.store import EventStore
lazy from starpulse.event_log.table_registry import clear_stamp, is_stamped, stamp_of, write_stamp
lazy from starpulse.event_log.tables import scheduler_runs
lazy from starpulse.github.adapters.outbound.carry_over import carry_over
lazy from starpulse.runtime.assembly import declared
lazy from starpulse.runtime.config import ConfigError, discover, load
lazy from starpulse.scheduler.model import ledger, toggle

__all__ = ["RETIRED_SUFFIX", "main", "maintain", "settled"]

logger = logging.getLogger(__name__)

#: What an imported file is renamed to, so the value it held can still be read by hand.
RETIRED_SUFFIX = ".imported"
#: The setting that records the old inbox file carried into the store, so a second run copies nothing.
INBOX_CARRIED = "github_inbox_carried"
#: How long a migrate waits on the live server's write lock, in seconds: far past the server's own 30 s wait, as a
#: refold that gave up mid-release left the store at a revision the live release lacked (2026-11-28). The release's
#: migrate budget bounds the whole run.
_BUSY_TIMEOUT = 600.0
#: The stamp family recording the schema revision whose refold finished, so a migrate that committed a revision and then
#: failed or died is found by `settled` and finished by the next one.
_REFOLD = "refold"
#: What a policy chain scaffolded before revision 4aec4004eced names its version table.
_PREFIXED_POLICY_TABLE = "starpulse_operator_policy_version"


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
    if not args.check:
        _refuse_prefixed_chain(parser, config.board.get("policy"), base)
    try:
        board, machines, *_ = declared(config, base)
    except (OSError, ValueError) as exc:
        parser.error(f"the board does not assemble: {exc}")
    if args.check:
        done = settled(url)
        print(json.dumps({"store": shown, "settled": done, "renames_or_drops": _pending_renames(url)}))
        return 0 if done else 1
    maintain(
        url,
        machines,
        base=base,
        state_dir=config.scheduler.state_dir,
        keys=board.keys,
        board_name=config.bridge.board,
        fold=True,
        inbox_files=config.github.inbox_files if config.github else None,
    )
    print(json.dumps({"store": shown}))
    return 0


def _refuse_prefixed_chain(parser: argparse.ArgumentParser, settings: object, base: Path) -> None:
    """Exit 2 while the operator's `[board.policy]` chain names the version table the migration renames: it would find
    none, and replay every policy migration."""
    if not isinstance(settings, dict) or "migrations" not in settings:
        return
    env = base / str(settings["migrations"]) / "env.py"
    named = settings.get("version_table") == _PREFIXED_POLICY_TABLE
    if named or (env.is_file() and _PREFIXED_POLICY_TABLE in env.read_text()):
        parser.error(
            f"[board.policy]: set `version_table`, and VERSION_TABLE in {env}, to operator_policy_version, then rerun: "
            f"{_PREFIXED_POLICY_TABLE} is renamed by this migration"
        )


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
    """Whether `maintain` has nothing to change: the store is at the chain's head, the stored snapshot holds the stamp
    of its table definition, the refold of the head revision finished and the lost criteria are restored. It writes
    nothing, and reads no stamp of a store behind the head, which may hold none of the tables."""
    engine = store_engine(url)
    try:
        return at_head(engine) and snapshots_built(engine) and _refolded(engine) and criteria_restored(engine)
    finally:
        engine.dispose()


def maintain(
    url: str,
    machines: Mapping[str, dict],
    *,
    base: Path | None = None,
    state_dir: str | None = None,
    keys: TaskKeys | None = None,
    board_name: str | None = None,
    fold: bool = False,
    inbox_files: str | None = None,
) -> None:
    """The work `HistoryStore` used to do on every open: the schema.

    With `board_name` (the config's `[bridge] board`) a Task stream with no UUID takes the v5 of it and its key; a store holding one is refused without it.

    With `inbox_files` (a glob for the old GitHub inbox databases) it copies their rows into the store once and leaves the files.

    With a `base` (the config's directory) it also imports the operator files found there, and in `state_dir` under it.
    With `fold` (the `starpulse migrate` run) it folds the Task History and the `machine:events` the store holds past
    the read model's checkpoints, placing machine tasks with `keys`, then runs the migration steps over the open Tasks
    (and gives an archived `kind-decide` Task its kind) and folds what they append, and once per store gives back the criteria revision 0113 deleted
    (`readmodel.lost_criteria`). It never rebuilds a row: a table's shape changes by
    a migration, and `starpulse replay` repairs a named Task. The stored snapshot is emptied only when its own table
    definition changed.
    """
    engine = store_engine(url, busy_timeout=_BUSY_TIMEOUT)
    try:
        migrate(engine, board_name)
        log = EventLog(url, engine=engine)  # opened after the migration: an unmigrated store refuses its events
        if fold:
            projector = Projector(engine, EventStore(engine), log=log, drawn=machines, keys=keys)
            projector.catch_up()
            report = run_steps(EventStore(engine), ReadModel(engine).unarchived_uuids())
            decide = {"decide-kind-field": STEPS["decide-kind-field"]}
            archived = run_steps(EventStore(engine), ReadModel(engine).archived_unkinded_decide_uuids(), decide)
            logger.info("migrate: gave archived decide tasks their kind in %d events", archived.appended)
            if archived.legacy:
                logger.warning("migrate: archived decide tasks left legacy: %s", ", ".join(archived.legacy))
            logger.info(
                "migrate: the steps appended %d events; %d open tasks stay legacy", report.appended, len(report.legacy)
            )
            if report.legacy:
                logger.warning("migrate: open tasks left legacy: %s", ", ".join(report.legacy))
            projector.catch_up()
            logger.info(
                "migrate: gave %d tasks back the criteria their History records",
                restore_criteria(engine, SearchIndex.open(engine)),
            )
            projector.restate_all()
            build_snapshots(engine)
            _record_refold(engine)
        if base is not None:
            import_files(log, base, base / (state_dir or ""))
        if inbox_files is not None:
            _carry_inbox(log, inbox_files)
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

    A setting a store already holds wins over its file, and a store that already holds runs ignores the ledger file; the
    file is retired either way, so an old one cannot come back after a reset.
    """

    _import_setting(log, toggle.KEY, state_dir / toggle.TOGGLE_FILE, "enabled")
    _import_runs(log.engine, state_dir / ledger.LEDGER_FILE)


def _carry_inbox(log: EventLog, pattern: str) -> None:

    if log.setting(INBOX_CARRIED) is not None:
        return
    files = sorted(glob.glob(pattern))
    for file in files:
        logger.info("migrate: carried the GitHub inbox from %s: %s", file, carry_over(log.engine, Path(file)))
    if files:
        log.set_setting(INBOX_CARRIED, pattern)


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


def _import_runs(engine: Engine, file: Path) -> None:

    try:
        text = file.read_text()
        written = file.stat().st_mtime
    except FileNotFoundError:
        return
    rows = [{**json.loads(line), "recorded_at": written} for line in text.splitlines() if line.strip()]
    with engine.begin() as db:
        if rows and db.execute(select(scheduler_runs.c.id).limit(1)).first() is None:
            db.execute(insert(scheduler_runs).values(task_uuid=task_uuid.of(bindparam("task"))), rows)
            logger.info("migrate: imported %d scheduler runs from %s", len(rows), file)
    _retire(file)


def _retire(file: Path) -> None:
    try:
        file.replace(file.with_name(file.name + RETIRED_SUFFIX))
    except OSError as exc:
        logger.warning("migrate: retiring %s failed: %s", file, exc)
