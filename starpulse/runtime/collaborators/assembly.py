"""Build the board, its feed and the history store a `serve` or a worker context runs on, without the HTTP server."""

import functools
import logging
import os
import threading
import time
from collections import ChainMap
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import Connection, Engine
from sqlalchemy.exc import DBAPIError

from starpulse.board.model.bindings import Policy
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.feed.keep import Keep
from starpulse.board.model.writes import ENGINE_WRITERS, TASK_ACTOR
from starpulse.event_log.database.opening import database_url
from starpulse.event_log.log import events as machine_events
from starpulse.event_log.log.event_log import EventLog, Followed, Sent, rebuild_in_append, write_in_append
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.harness.model.harness import DOCUMENT as SESSION_DOCUMENT
from starpulse.harness.model.harness import SESSION_MACHINES
from starpulse.machine_engine.model.workflow_names import qualifier
from starpulse.pulls.model.ci import CiError, attach, attach_document
from starpulse.runtime.collaborators import row_follow
from starpulse.runtime.config.loading import Config, ConfigError, discover, load, refuse_unlisted_kinds, runs_adapter
from starpulse.scheduler.model.config import ACTOR as SCHEDULER_ACTOR

if TYPE_CHECKING:
    from starpulse.board import NativeBoard
    from starpulse.board.model.cells import Budgets
    from starpulse.pulls.adapters.outbound.pulls import PullStore
lazy from starpulse.board.adapters import policy_store, project_machines
lazy from starpulse.board.adapters.milestone_machine import MILESTONE_MACHINES
lazy from starpulse.board.adapters.native import board as native
lazy from starpulse.board.application.queries.machine_tasks import MachineDeltas
lazy from starpulse.bridge.following.intake import STREAM, Intake
lazy from starpulse.bridge.publishing.metrics import ConsumerLag
lazy from starpulse.event_log.machines.machine_store import MachineStore
lazy from starpulse.event_log.readmodel import retention
lazy from starpulse.event_log.readmodel.machine.place import MachinePlacer
lazy from starpulse.event_log.store.machine_registry import BOARD_ACTIVATIONS, TASK_MACHINE
lazy from starpulse.github.adapters.outbound.github import GITHUB_MACHINES, GitHubAdapter
lazy from starpulse.github.adapters.outbound.pull.store import check_standings
lazy from starpulse.history.adapters.outbound.history import HistoryStore
lazy from starpulse.intake.receiving.consume import dead_letter_metrics
lazy from starpulse.pulls.ports.stored_pulls import PULL_URL
lazy from starpulse.runtime.sessions import reopen as session_reopen
lazy from starpulse.sessions import states

__all__ = ["declared", "documents", "follow_board", "history_store"]

logger = logging.getLogger(__name__)


def _holder_activity(
    config: Config, engine: Engine, redraw: Callable[[str], object]
) -> Callable[[str, str], dict[str, Any]]:
    harnesses = functools.cache(
        config.session_harnesses
    )  # built at the first card that asks, so a worker that draws none never imports them
    reach = functools.cache(lambda: session_reopen.reaching_machine(config, engine))
    return lambda holder, continuation: states.holder_activity(
        engine, harnesses(), holder, continuation, time.time(), reach(), redraw
    )


@functools.cache
def _pull_store(engine: Engine) -> PullStore:
    """The scheduler's one store of pull requests: building it reads every open and recent row, so it is built once."""
    from starpulse.pulls.adapters.outbound.pulls import PullStore

    return PullStore(engine)


def own_pull_merged(log: EventLog, agent: Mapping[str, Any]) -> bool:
    """Whether a pull request `agent` owns has merged; the scheduler reads it through `runtime`, as no context imports another.

    Asked of every Ready task on every tick, so it reads only the rows of the pull requests `agent` delivers."""
    from starpulse.pulls.adapters.outbound.requests import merged  # only the scheduler worker needs them

    if not agent["delivered"]:
        return False
    store = _pull_store(log.engine)
    cited = [PULL_URL.fullmatch(url) for url in agent["delivered"]]
    store.refresh([(found[1], int(found[2])) for found in cited if found])
    return merged(store, dict(agent))


def live_instances(config: Config) -> list[str]:
    """The runs instances whose workflows `domains_of` reads from the adapter: a read can come back short."""
    return [
        instance.name
        for instance in config.runs
        if instance.url and not instance.domains and hasattr(runs_adapter(instance.type), "domains")
    ]


def domains_of(config: Config) -> dict[str, tuple[str, ...]]:
    """The config's domains plus those a runs adapter reads from its workflows (`domains(url)`, optional), as
    `<instance>/<workflow>`, for an instance whose config lists no domains of its own; read once as the server starts.

    An instance the adapter cannot read contributes none, so its workflows are drawn outside any domain until a restart.
    """
    merged: dict[str, tuple[str, ...]] = dict(config.qualified_domains())
    for instance in config.runs:
        if not instance.url or instance.domains:
            continue
        read = getattr(runs_adapter(instance.type), "domains", None)
        if read is None:
            continue
        try:
            tagged = read(instance.url)
        except OSError, ValueError:
            continue
        for domain, names in tagged.items():
            merged[domain] = (*merged.get(domain, ()), *(f"{instance.name}/{n}" for n in names))
    return merged


def declared(
    config: Config, base: Path, *, stored: bool = True
) -> tuple[NativeBoard, dict[str, dict], Mapping[str, Sequence[str]], Policy | None]:
    """The board the config's `[board]` adapter builds, the machines it and the harness adapters draw, the config's
    domains and the stored policy: all a reader of the declarations, with no feed, needs. Raises ValueError as
    `assemble` does. With `stored` false the store's policy and Board machine are left unread, as a store not yet
    migrated may spell them in a way this release refuses."""
    url = database_url(config.database_url, base)
    refuse_unlisted_kinds(config.board, policy_store.listed_kinds(url))
    rows = policy_store.held(url) if stored else None
    active = policy_store.active_board(url) if stored else None
    board = native.NativeBoard({**config.board, "policy_rows": rows}, base, active)
    domains = domains_of(config)
    qualify = qualifier(domains)
    # `[board.actor]` makes the task actor a writer the machine may name beside the adapters' workflows; the scheduler is always one.
    # An instance read live at startup may list short, so its writers are warned about, not refused (`<instance>/*`).
    listed = [
        *(name for names in domains.values() for name in names),
        *(f"{name}/*" for name in live_instances(config)),
    ]
    drawn = board.machines(
        qualify, [*listed, SCHEDULER_ACTOR, *([TASK_ACTOR, ENGINE_WRITERS] if config.task_actor else [])]
    )
    # Every harness adapter writes the session machine, so the page draws it unless the board declares a machine of that name.
    machines = {**drawn, **{name: m for name, m in SESSION_MACHINES.items() if name not in drawn}}
    if config.ci:
        try:
            machines = attach(machines, config.ci)
        except CiError as exc:
            raise ConfigError(str(exc)) from exc
    return board, machines, domains, rows


def documents(config: Config, base: Path) -> dict[str, Mapping[str, Any]]:
    """Each machine document `declared` draws by name: the Board's under `board`, the project's files, the session table
    unless the board declares a machine of its name, and the CI machine when `[ci]` attaches it. With the Board's file
    removed, its document is the version active in the store."""
    board = base / str(config.board["machine"]) if "machine" in config.board else None
    stored_board = None
    if board and not board.exists():
        stored_board = policy_store.active_board(database_url(config.database_url, base))
    held = project_machines.documents(base, None if stored_board else board)
    if stored_board:
        held = {"board": stored_board} | held
    held = {SESSION_DOCUMENT["name"]: SESSION_DOCUMENT} | held
    return attach_document(held, config.ci) if config.ci and "board" in held else held


def assemble(
    config: Config,
    base: Path,
    keeps: Callable[[], Sequence[Keep]] | None,
    read_model: ReadModel,
) -> tuple[NativeBoard, BoardFeed]:
    """The board the config's `[board]` adapter builds, and the feed that draws it from `read_model`; `base` is the config's directory.

    `keeps` reads how long each view keeps a Done card (None: a day); an open task is always drawn.
    """
    board, machines, domains, rows = declared(config, base)
    board.read_pulls_with(lambda log: _pull_reads(log, read_model))
    qualify = qualifier(domains)
    phase_machine, delivery_phase = native.declared_phases(config.board)
    if unknown := [name for name in (phase_machine, delivery_phase) if name and name not in machines]:
        raise ValueError(f"board: {', '.join(unknown)} names no machine of this board's declared machines")
    feed = BoardFeed(
        read_model,
        keeps,
        board.keys,
        machines=machines,
        roles=board.roles,
        domains=domains,
        processes=config.qualified_processes(),
        phase_machine=phase_machine,
        delivery_phase=delivery_phase,
        sequences=config.sequences,
        cues=board.cues(qualify),
        source=board.source,
        standing=board.standing,
        readable=board.readable,
        alert_rules=config.alert_rules,
        board_name=config.bridge.board,
        activity=_holder_activity(config, read_model.engine, lambda task: feed.redraw(task)),
        default_profiles=config.board.get("default_profiles", {}),
        time_budgets=cast("Budgets", config.board.get("time_budgets", {})),
        changes=GitHubAdapter(),
        timezone=config.timezone,
        render_approval=config.render_approval,
    )
    return board, feed


def follow_board(
    config: Config, base: Path, board: NativeBoard, feed: BoardFeed, log: EventLog, stop: StopEvent
) -> None:
    """On a thread until `stop`, swap `board` and `feed` to each Board machine version another activation makes active.

    A version this process cannot build is logged and built again, the board judging by the one it had until then."""
    if "machine" not in config.board:
        return

    store = MachineStore(log.engine)
    applied = board.document  # set once a swap reached every holder, so one that raised part way is made again

    def reread() -> None:
        nonlocal applied
        active = store.active_definitions([TASK_MACHINE]).get(TASK_MACHINE)
        if active is None or active == applied:
            return
        fresh, machines, domains, _ = declared(config, base)
        cues = fresh.cues(qualifier(domains))
        board.swap(fresh)
        rebuild_in_append()  # an appending writer compiled the old version
        feed.swap_board(machines["board"], cues)
        applied = fresh.document  # `declared` reads the store again, so a later activation may be what it built

    follow = (stop, reread, "board: following the activations failed; retrying", BOARD_ACTIVATIONS)
    threading.Thread(target=log.run_on_wake, args=follow, name="board-follow", daemon=True).start()


def _pull_reads(log: EventLog, model: ReadModel) -> Any:
    """The forge adapter the Board's pull request settles ask: its reads of GitHub, and the ends it finds posted to `log`."""
    from starpulse.board.adapters.native.board import HOOK_TIMEOUT
    from starpulse.github.adapters.outbound.forge_reads import GitHubReads
    from starpulse.github.adapters.outbound.rest import connect
    from starpulse.pulls.adapters.outbound.links import PullLinks
    from starpulse.runs.adapters.inbound.log_ingest import LogIngest

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    return GitHubReads(connect(token, HOOK_TIMEOUT, caller="board"), LogIngest(log), PullLinks(model))


def worker_board(config: Config, base: Path, log: EventLog, stop: StopEvent) -> tuple[NativeBoard, BoardFeed]:
    """The board and feed of a worker beside `serve`: the feed reads the read model every writer saves and publishes
    its task and machine-row deltas, and the board is attached to `log`, so its writes append the History events and save the rows. The task actor hands a finished delivery's verdict to its holder from a machine `move` delta.
    Raises ValueError as `assemble` does."""
    board, feed, model = _read_model_board(config, base, log)
    follow_board(config, base, board, feed, log, stop)
    row_follow.follow(feed, stop, log)
    MachineDeltas(feed, model, log).follow(stop)
    return board, feed


def scheduler_board(config: Config, base: Path, log: EventLog, stop: StopEvent) -> tuple[NativeBoard, BoardFeed]:
    """The board and feed of the Scheduler: every question is answered from the read model and nothing is folded here.
    Its task deltas are polled from the read model by `scheduler.adapters.changes` and its machine-row deltas follow
    `machine:events`; both end with `stop`.
    Raises ValueError as `assemble` does."""
    from starpulse.scheduler.adapters.changes import follow_changes

    board, feed, model = _read_model_board(config, base, log)
    follow_board(config, base, board, feed, log, stop)
    follow_changes(feed, stop, log)
    MachineDeltas(feed, model, log).follow(stop)
    return board, feed


def _read_model_board(config: Config, base: Path, log: EventLog) -> tuple[NativeBoard, BoardFeed, ReadModel]:
    """The assembled board and feed over the read model, attached to `log` and ready, with no follower started."""
    model = ReadModel(log.engine)
    board, feed = assemble(config, base, None, model)
    # A write saves its row and search entry beside its History events, so this worker's writes (the task actor's moves) need the log.
    board.attach(log)
    feed.ready.set()
    return board, feed, model


def history_store(config: Config, base: Path, machines: Mapping[str, dict]) -> HistoryStore:
    """StarPulse's store at `database_url` or beside the config: the one history `serve` records into and the page reads.

    Opening it puts every StarPulse table, the event log's included, on that database. It reads the pull request,
    `pr-checks` and milestone machines beside the board's, so a task's checks verdict is in its events and a pull request's
    and a milestone's moves are known.
    """

    own = {**{name: GITHUB_MACHINES[name] for name in ("pull-request", "pr-checks")}, **MILESTONE_MACHINES}
    return HistoryStore(
        database_url(config.database_url, base),
        # a view, so a swapped Board machine is the one read; a ChainMap writes its first map alone
        ChainMap(own, cast("MutableMapping[str, dict]", machines)),
        check_standings=check_standings,
    )


def write_history_with_events(configured: Path | None) -> None:
    """Have this process write each machine event's history rows and place it on its task's machine row in the
    transaction that appends it (the store's writer does both for a process that routes to it).

    `configured` is the `--config` it was started with. The config and the store are read at its first such append, or at `warm_in_append`, which the API calls once its store is open."""

    def build():
        path = discover(configured)
        config = load(path)
        base = path.parent if path else Path.cwd()
        board, machines, *_ = declared(config, base)
        history = history_store(config, base, machines)
        record = history.write_machine
        placer = MachinePlacer(machines, board.keys, board.roles)
        place = placer.write

        def write(db: Connection, event_id: str, fields: dict) -> None:
            record(db, event_id, fields)
            try:
                with db.begin_nested():  # an unplaced entry is placed by `place_logged`; the history rows stay
                    place(db, event_id, fields)
            except DBAPIError:
                raise
            except Exception:
                logger.warning("no machine row placed %s; its history rows are kept", event_id, exc_info=True)

        def sent(fields: Mapping[str, Any]) -> Sent:
            edge, count = history.state_only(fields)

            def after(new: bool) -> None:
                if new:
                    count()

            return Sent(board.keys, edge, after)

        return Followed(write, sent)

    write_in_append(machine_events.STREAM, build)


def intake_metrics(config: Any) -> Callable[[], str]:
    """The pending count and oldest pending age of every consumer of the `intake` stream and the dead letters held, for the
    page's `/metrics`; read from the NATS server at each scrape, so a consumer of any adapter is on it, and empty while the
    server does not answer."""
    url = f"nats://127.0.0.1:{config.bridge.port}"
    stream = Intake(url)
    lag = ConsumerLag((STREAM, stream, stream.consumers), kind="intake").exposition
    dead = dead_letter_metrics(url)
    return lambda: lag() + dead()


def prune_done(log: EventLog, config: Config, base: Path) -> tuple[int, list[str]]:
    """One pass of the retention prune: each task Done 30 days ago with every row naming it, each pull request closed
    that long ago that no task links and each milestone closed or archived that long ago that holds no task and that no
    unmet wait names; the number of tasks and pull requests it pruned and the keys of the milestones."""
    pruned, milestones = retention.prune(
        log.engine, declared(config, base)[0].roles.done, root=native.board_folder(config.board, base)
    )
    logger.info("Retention: pruned %d tasks and pull requests and %d milestones", pruned, len(milestones))
    return pruned, milestones
