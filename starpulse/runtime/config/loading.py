"""StarPulse's one config file: its board, its history database, and which runs adapters run.

The history store is a `sqlite:///` file, the only database StarPulse supports.
Each setting that holds one value is also read from its variable (`config.env`), which wins over the file.
With no file the view runs as an individual-contributor view of its own
Markdown board in `./.starpulse/board`, keeping its history in a SQLite file, with no runs adapter.

The `[board]` table names the board by `type` (`native`, the only one); the rest of the table is that
board's settings. `database_url` is the SQLAlchemy URL of the history store (`starpulse.history.adapters.outbound.history`).

Each `[[runs]]` table is one instance of a runs adapter: its `name`, the adapter module `type` (a built-in name from
`board.model.adapter_types`, or the dotted path of a module an installed package provides), the `url` it reads, where its runner starts a run (`start_url`) and the `domains` that
group its workflows on the page. A workflow is shown as `<instance>/<workflow>`, so two instances can
carry the same workflow name.
"""

import importlib
import logging
import math
import os
import shlex
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from ipaddress import IPv4Network, IPv6Network
from itertools import combinations
from pathlib import Path
from types import ModuleType
from typing import Any

from pydantic import ValidationError

from starpulse.actor.model.limits import SessionLimits
from starpulse.agent_tools.steps.project import Project, ProjectError, parse_project
from starpulse.board.model.adapter_types import module_name
from starpulse.board.model.commit_keys import CommitKeys
from starpulse.bridge.subjects.subscriptions import parse_rules
from starpulse.contracts.tasks.classification import ALLOWED
from starpulse.contracts.values.spelling import respelled, spelled
from starpulse.event_log.database.location import DEFAULT_FILE, database_url, project_folder
from starpulse.github.model.settings import GitHub, parse_github
from starpulse.harness.model.analytics import Analytics, AnalyticsError, parse_analytics
from starpulse.harness.model.claude_code_config import OTLP_PORT, ClaudeCode
from starpulse.harness.model.harnesses import Harnesses, load_harnesses
from starpulse.intake.declaration.catalog import parse_claude_code
from starpulse.intake.declaration.rows import enabled as enabled_adapters
from starpulse.pulls.model.pins import Repo
from starpulse.runs.model.config import Producer, RunsInstance
from starpulse.runtime.config.env import overlay
from starpulse.runtime.config.file import discover, linked_folder, variable
from starpulse.runtime.config.model import (
    WORKER_MEMORY_MB,
    AccountFile,
    ConfigFile,
    RepoFile,
    RunsInstanceFile,
    memory_limit,
)
from starpulse.runtime.nats_server.server import DEFAULT_STORE, Bridge
from starpulse.scheduler.model.config import Scheduler, SchedulerError, parse_scheduler
from starpulse.sessions.harness import ADAPTERS, configured
from starpulse.sessions.ports.harness import Account, SessionHarness
from starpulse.sessions.ports.notify import DIRECTORY
from starpulse.sessions.workspace import WorkspaceSettings
from starpulse.ssh import SshRoute

_DEFAULTS = ConfigFile()
_KEYS = set(ConfigFile.model_fields)
logger = logging.getLogger(__name__)

__all__ = [
    "AccountFile",
    "Config",
    "ConfigError",
    "MemoryLimit",
    "discover",
    "load",
    "runs_adapter",
]


class ConfigError(ValueError):
    """The config file is not one the view can run from; `unknown_keys` names the keys it refused as unknown."""

    def __init__(self, message: str, unknown_keys: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.unknown_keys = tuple(unknown_keys)


@dataclass(frozen=True)
class Release:
    """The `[release]` table: StarPulse moves a Waiting task to Ready once its dependencies settle."""

    settle: str | None = None
    """`pin-bump` holds a dependency whose pull request is in a `[[repos]]` repository until the parent's pin bump applies
    it; `release` holds one whose pull request is in `repo` until the running build contains its merge commit; none: a
    dependency settles when its task is Done."""
    repo: str | None = None
    """The name of the repository the running build comes from, for `settle = "release"`."""


def runs_adapter(kind: str) -> ModuleType:
    """The runs adapter module `kind` names, which offers `follow(url, runs, log)`, and optionally `declared_params(url, workflow)` and `domains(url)`."""
    if not isinstance(kind, str) or not all(part.isidentifier() for part in kind.split(".")):
        raise ConfigError(f"no runs adapter of type {kind}")
    try:
        target = module_name(kind)
        module = importlib.import_module(target)
    except ValueError as exc:
        raise ConfigError(f"no runs adapter of type {kind}") from exc
    except ModuleNotFoundError as exc:
        if exc.name and (target == exc.name or target.startswith(f"{exc.name}.")):
            raise ConfigError(f"no runs adapter of type {kind}") from exc
        raise ConfigError(f"runs adapter {kind} failed to import: {exc}") from exc
    except ImportError as exc:
        raise ConfigError(f"runs adapter {kind} failed to import: {exc}") from exc
    if not callable(getattr(module, "follow", None)):
        raise ConfigError(f"{kind} is not a runs adapter: it needs follow(url, runs, log)")
    return module


def _instance(table: RunsInstanceFile, base: Path) -> RunsInstance:
    try:
        runs_adapter(table.type)
    except ConfigError as exc:
        raise ConfigError(f"runs instance {table.name}: {exc}") from exc
    flat, processes = _domains(table.domains)
    commit = CommitKeys(**table.commit.model_dump()) if table.commit is not None else None
    ssh = None
    if table.ssh_host:
        key = base / Path(table.ssh_key).expanduser() if table.ssh_key else None
        ssh = SshRoute(table.ssh_host, user=table.ssh_user, port=table.ssh_port, key=key)
    return RunsInstance(table.name, table.type, table.url, flat, processes, commit, table.start_url, ssh)


def _domains(
    raw: dict[str, list[str] | dict[str, list[str]]],
) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[tuple[str, tuple[str, ...]], ...]]]:
    """A runs instance's `domains`: each domain is a workflow list, or a table of process name to workflow list."""
    domains: dict[str, tuple[str, ...]] = {}
    processes: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {}
    for domain, value in raw.items():
        if isinstance(value, dict):
            ordered = tuple((proc, tuple(ws)) for proc, ws in value.items())
            domains[domain] = tuple(sorted(w for _, ws in ordered for w in ws))
            processes[domain] = ordered
        else:
            domains[domain] = tuple(value)
            processes[domain] = ()
    return domains, processes


def _repos(tables: list[RepoFile]) -> tuple[Repo, ...]:
    return tuple(Repo(table.name, table.path) for table in tables)


@dataclass(frozen=True)
class MemoryLimit:
    """A worker child's memory limits in megabytes: past `soft_mb` it is replaced, past `hard_mb` it is killed."""

    soft_mb: int
    hard_mb: int


#: The limit of each child `serve` supervises when `worker_memory` does not name one.
WORKER_MEMORY = {context: MemoryLimit(soft, hard) for context, (soft, hard) in WORKER_MEMORY_MB.items()}


def _worker_memory(file: ConfigFile) -> dict[str, MemoryLimit]:
    """The packaged limits with each `[worker_memory.api]` and `[worker_memory.contexts]` key laid over them."""
    return {**WORKER_MEMORY, **{c: MemoryLimit(*memory_limit(c, t)) for c, t in file.worker_memory.items()}}


@dataclass(frozen=True)
class Config:
    runs: tuple[RunsInstance, ...] = ()
    harnesses: Harnesses | None = None
    """The tiers and per-harness models `harnesses_file` declares; none when the config names no file."""
    validation_profile: Path | None = None
    """The file `validation_profile_file` names, unread: the writer child applies it and a refused one stops no start."""
    board: Mapping[str, object] = field(default_factory=dict)
    """The `[board]` table, the native board's settings."""
    database_url: str | None = None
    """The history store's SQLAlchemy URL; None keeps it in a SQLite file beside the config."""
    source_rules: tuple[tuple[str, str, str], ...] = ()
    """`[store] source_rules`, each `(match, producer, key)`: how an upgrade of the store reads older task sources."""
    producers: tuple[Producer, ...] = ()
    """The systems that post machine events as CloudEvents, each with its token variable, machines and actors."""
    repos: tuple[Repo, ...] = ()
    """The repositories whose merges apply through the parent's pin bump (`[[repos]]`)."""
    accounts: tuple[Account, ...] = ()
    """Each harness's accounts in the order the config lists them (`[[accounts]]`)."""
    ci: tuple[str, ...] = ()
    """The Board states the shipped `ci` machine is attached to as a submachine (`[ci] states`); none: it is not drawn."""
    scheduler: Scheduler = field(default_factory=Scheduler)
    """The policy the scheduler runs under (`[scheduler]`); every key is optional, so no block is the defaults."""
    faro_url: str | None = None
    """The Faro collector the page sends its web vitals and timings to; none: it sends nothing."""
    task_search_url: str | None = None
    """The task search `board_search` asks; none: the tool is not listed."""
    alert_owner_prefix: str | None = None
    """The label prefix of an alert's owner task, which `/metrics` ages; none: no owner series."""
    github_token_env: str | None = None
    """The environment variable whose value `serve` exports as `GITHUB_TOKEN` and `GH_TOKEN` before any worker starts; unset, both are left as they were."""
    webhook_producer: str | None = None
    """The producer `POST /intake/grafana` saves each notice under as an `alert-notice` event; none: the route answers 404."""
    webhook_token_env: str | None = None
    """The environment variable holding the bearer token `POST /intake/grafana` requires."""
    pull_requests: bool = _DEFAULTS.pull_requests
    """`serve` keeps the pull request store, current from the lifecycle events and webhook deliveries; false: no store is kept, so an instance beside another that reads the same repositories keeps no second copy."""
    start_sessions: bool = _DEFAULTS.start_sessions
    """Whether this server starts or resumes any session."""
    start_stored_adapters: bool = _DEFAULTS.start_stored_adapters
    """Whether the stored adapters are read, so `serve` starts them; false leaves `claude_code`, `github` and
    `producer_intakes` empty."""
    overlapping_rules: str = _DEFAULTS.overlapping_rules
    """What a save does with two rules that could move one task at once: `refuse` it, or `report` them and store it."""
    worker_memory: Mapping[str, MemoryLimit] = field(default_factory=lambda: dict(WORKER_MEMORY))
    """The memory limits `serve` holds each worker child to: past `soft_mb` it replaces the child (starts a new one, then stops the old), past `hard_mb` it kills and restarts it. Keyed by context, `pulls`, `scheduler`, `runs`, `history` and `search`."""
    tls: tuple[Path, Path] | None = None
    """The certificate and key `tls_cert` and `tls_key` name: `serve` answers TLS; none is cleartext."""
    host: str = _DEFAULTS.host
    """The address `serve` and `api` listen on when no `--host` is given."""
    port: int = _DEFAULTS.port
    """The port they listen on when no `--port` is given."""
    writers: tuple[IPv4Network | IPv6Network, ...] = tuple(_DEFAULTS.writers)
    """The networks a write may come from (`writers`); the API refuses any other source 403."""
    harness: str = _DEFAULTS.harness
    """The harness adapter's name (`harness`); `session_harness` builds it."""
    analytics: Analytics = field(default_factory=Analytics)
    """What the instance's agents' telemetry is read against (`[analytics]`); no table: no roots or stops."""
    release: Release | None = None
    """The `[release]` table: None releases no task, so a config without it leaves release to whoever does it today."""
    task_actor: bool = False
    """The `[board.actor]` table is present: `serve` runs the task actor, which moves a task on the facts its lane waits on and replaces the release pass."""
    board_repo: str | None = None
    """`[board.actor] repo`, the `owner/name` the board's own pull requests live in: the actor renders them as a bare `PR #N`."""
    merge_label: str | None = None
    """`[board.actor] merge_label`, the pull request label that gives merge intent: adding it to or removing it from a pull request a task links does the same to the task; none: no label is mirrored."""
    alert_rules: Path | None = None
    """`[board] alert_rules`, the Grafana alerting file from beside the config: a park on an alert subject none of its rules publishes is refused; none: any rule is accepted."""
    owner_source: str = ""
    """The `source` prefix of the tasks the actor closes once the board repository's main passes its required checks and no open task waits on them (`[board.actor]` `owner_source`); none: it closes none."""
    sequences: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """The phases a task of each type goes through (`[sequences]`), with `default` for an unnamed type; no table: none."""
    awaits: tuple[str, ...] = ()
    board_fault_deploy: str | None = None
    """The deploy component whose `applied` event releases a task whose start failed on a board fault (`board_fault_deploy`); none: kept as a failed run."""
    account_room_alert: str | None = None
    """The alert whose `firing` event stops the scheduler starting a task until its `resolved` (`account_room_alert`); none named: none waits."""
    """The machines whose unfinished placement of a task holds its settled session (`awaits`); none named: none."""
    project: Project = field(default_factory=Project)
    """The project's own command line for each step a shipped skill names (`[project.commands]`); no table: none is mapped."""
    claude_code: ClaudeCode | None = None
    """The Claude Code adapter, from the enabled `claude_code` adapter row: the `pulls` child receives its exports and the
    `contexts` child folds them. None enabled: none runs."""
    producer_intakes: tuple[str, ...] = ()
    """The sender adapters (`job`, `deploy`, `grafana`, `agent`) the `pulls` child opens on the intake receiver, from the enabled adapter rows."""
    github: GitHub | None = None
    """The GitHub adapter the `pulls` child runs on the intake receiver, from the enabled `github` adapter row; none
    enabled: none runs."""
    session: SessionLimits = field(default_factory=SessionLimits)
    """The times and counts the task actor holds a session to (`[session]`)."""
    workspace: WorkspaceSettings = field(default_factory=WorkspaceSettings)
    """The workspace a task gets (`[workspace]`)."""
    bridge: Bridge = field(default_factory=Bridge)
    """The NATS server `serve` supervises as its `nats` child (`[bridge]`), which it requires."""

    @property
    def render_approval(self) -> str:
        """`[board] render_approval`, the opening of the criterion a task carries for the operator's render approval: it
        lifts a `standard` default model to `deep` at effort `high`, and merging the task's pull requests checks it.
        None is empty."""
        return str(self.board.get("render_approval", ""))

    @property
    def timezone(self) -> str:
        """`[board] timezone`, the IANA zone the board's day starts at midnight in."""
        return str(self.board.get("timezone", "UTC"))

    @property
    def receiver_address(self) -> tuple[str, int] | None:
        """Where the shared intake receiver listens: the `github` adapter's `host` and `port`, else, for `claude_code`
        alone, its `host` and OTLP's own port, else, for the producer adapters alone, loopback and OTLP's port. None while
        none is enabled."""
        if self.github:
            return self.github.host, self.github.port
        if self.claude_code:
            return self.claude_code.host, OTLP_PORT
        return (_intake_host(), OTLP_PORT) if self.producer_intakes else None

    @property
    def contexts_metrics_address(self) -> tuple[str, int] | None:
        """Where the `contexts` worker serves what it counts: `[bridge] contexts_metrics_port` on the intake receiver's
        host, else loopback. None while the port is unset, when it serves none."""
        if not self.bridge.contexts_metrics_port:
            return None
        receiver = self.receiver_address
        return (receiver[0] if receiver else "127.0.0.1"), self.bridge.contexts_metrics_port

    def reads_domains_at_start(self) -> bool:
        """Whether an instance lists no domains and its adapter reads them from its workflows as `serve` starts."""
        return any(i.url and not i.domains and hasattr(runs_adapter(i.type), "domains") for i in self.runs)

    def qualified_domains(self) -> dict[str, tuple[str, ...]]:
        """Every instance's domains as `<instance>/<workflow>`, one entry per domain name, in first-seen order."""
        merged: dict[str, tuple[str, ...]] = {}
        for instance in self.runs:
            for domain, workflows in instance.domains.items():
                merged[domain] = (*merged.get(domain, ()), *(f"{instance.name}/{w}" for w in workflows))
        return merged

    def session_harness(self, transcripts: str | None = None) -> SessionHarness:
        """The harness adapter `harness` names, over this process's environment and the `transcripts` directory the caller
        names, else the board's."""
        return configured(self.harness, os.environ, transcripts or self.board.get("transcripts"))

    def session_harnesses(self) -> dict[str, SessionHarness]:
        """Each shipped adapter by name: the configured one as `session_harness`, the others over their own transcripts."""
        return {
            name: self.session_harness() if name == self.harness else configured(name, os.environ) for name in ADAPTERS
        }

    def qualified_processes(self) -> dict[str, tuple[tuple[str, tuple[str, ...]], ...]]:
        """Every instance's processes with workflows as `<instance>/<workflow>`, per domain name, in first-seen order."""
        merged: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {}
        for instance in self.runs:
            for domain, packages in instance.processes.items():
                qualified = tuple((proc, tuple(f"{instance.name}/{w}" for w in ws)) for proc, ws in packages)
                merged[domain] = (*merged.get(domain, ()), *qualified)
        return merged


def _scheduler(raw: object) -> Scheduler:
    """The `[scheduler]` table's policy, or the defaults when the config has none; a refusal is a `ConfigError`."""
    if raw is None:
        return Scheduler()
    try:
        return parse_scheduler(raw)
    except SchedulerError as exc:
        raise ConfigError(str(exc)) from exc


def _analytics(raw: object) -> Analytics:
    """The `[analytics]` table, or the empty one when the config has none; a refusal is a `ConfigError`."""
    try:
        return parse_analytics(raw)
    except AnalyticsError as exc:
        raise ConfigError(str(exc)) from exc


def _sequences(raw: dict[str, list[str]] | None) -> dict[str, tuple[str, ...]]:
    return {kind: tuple(phases) for kind, phases in (raw or {}).items()}


def _project(raw: object) -> Project:
    """The `[project]` table, or the empty one when the config has none; a refusal is a `ConfigError`."""
    if raw is None:
        return Project()
    try:
        return parse_project(raw)
    except ProjectError as exc:
        raise ConfigError(str(exc)) from exc


def _intake_host() -> str:
    """The address the intake receiver binds where no adapter row names one: the image sets every interface."""
    return os.environ.get("STARPULSE_INTAKE_HOST") or "127.0.0.1"


def _hosted(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A stored intake adapter `row`, its `host` filled where it names none."""
    return None if row is None else {"host": _intake_host(), **row}


def _claude_code(raw: object) -> ClaudeCode | None:
    """The Claude Code adapter a stored row configures, or None when none is enabled; a refusal is a `ConfigError`."""
    try:
        return parse_claude_code(raw)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def _github(raw: object) -> GitHub | None:
    """The GitHub adapter a stored row configures, or None when none is enabled; a refusal is a `ConfigError`."""
    if raw is None:
        return None
    try:
        return parse_github(raw)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def _senders(rows: Mapping[str, Mapping[str, Any]]) -> tuple[Producer, ...]:
    """The adapters whose row names a password variable, so a sender holding it may post what they keep."""
    return tuple(
        Producer(name, row["token_env"], tuple(row.get("machines", ())), row.get("adapter"))
        for name, row in rows.items()
        if row.get("token_env")
    )


def _producer_intakes(rows: Mapping[str, Mapping[str, Any]]) -> tuple[str, ...]:
    """The sender adapters with a route on the intake receiver. A `grafana` or `agent` row that keeps no machine takes no
    event there, so it alone opens no receiver: `starpulse init` writes such an `agent` row."""
    kept = (name for name in ("grafana", "agent") if rows.get(name, {}).get("machines"))
    return (*(name for name in ("job", "deploy") if name in rows), *kept)


def _adapters(file: ConfigFile, path: Path | None) -> dict[str, dict[str, Any]]:
    """The enabled adapters' stored settings, by name: the Admin API's rows in the store the config names. A config with
    `start_stored_adapters` false runs none."""
    if not file.start_stored_adapters:
        return {}
    return enabled_adapters(database_url(file.database_url, path.parent if path else Path.cwd()))


def _release(file: ConfigFile) -> Release | None:
    """The `[release]` table, or None when the config has none."""
    if file.release is None:
        return None
    return Release(file.release.settle, file.release.repo)


def _folder(path: Path | None) -> Path:
    """Where the config's relative paths are read from: beside the file, or with none the working directory."""
    return path.resolve().parent if path else Path.cwd()


def _tls(file: ConfigFile, path: Path | None) -> tuple[Path, Path] | None:
    """The certificate and key `tls_cert` and `tls_key` name, from the config's folder; the model holds them to both or
    neither. Whether they exist is `serve`'s to check: a client reads the same config and never opens them, and a release
    can name them before the host issues them."""
    if file.tls_cert is None or file.tls_key is None:
        return None
    return _folder(path) / file.tls_cert, _folder(path) / file.tls_key


def _refuse_left_behind(file: ConfigFile, path: Path | None) -> None:
    """Refuse a settings file in `.starpulse/` while what it keeps beside itself by default is only in the project's
    folder, where a settings file at the root kept it: opening the store would else start an empty board."""
    if path is None:
        return
    folder = path.resolve().parent
    if (project := project_folder(folder)) == folder:
        return
    kept = (
        (file.database_url, (DEFAULT_FILE, f"{DEFAULT_FILE}-wal", f"{DEFAULT_FILE}-shm")),
        (file.bridge.store_dir, (DEFAULT_STORE,)),
        (file.bridge.sessions_dir, (DIRECTORY,)),
    )
    left = [
        str(project / name)
        for configured_place, names in kept
        if configured_place is None and not (folder / names[0]).exists() and (project / names[0]).exists()
        for name in names
        if (project / name).exists()
    ]
    if left:
        raise ConfigError(
            f"{', '.join(left)} left in the project folder, but StarPulse keeps them beside {path} now. With StarPulse "
            f"stopped, move them: `{shlex.join(['mv', *left, f'{folder}/'])}`"
        )


def _dotted(loc: Sequence[int | str]) -> str:
    """A pydantic error location in the config's own spelling: `runs[0].name`."""
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else part
    return out


def _refusal(exc: ValidationError) -> ConfigError:
    """The first violation as one line naming its key; every key it refused as unknown is listed beside it."""
    errors = exc.errors()
    where = _dotted(errors[0]["loc"])
    text = errors[0]["msg"].removeprefix("Value error, ")
    unknown = [_dotted(error["loc"]) for error in errors if error["type"] == "extra_forbidden"]
    return ConfigError(f"{where}: {text}" if where else text, unknown)


def _file(written: Mapping[str, Any]) -> ConfigFile:
    """The settings `written`, each fixed value in any spelling; only a file the model refuses pays for the lookup."""
    try:
        return ConfigFile.model_validate(written)
    except ValidationError:
        return ConfigFile.model_validate(respelled(ConfigFile.model_json_schema(), written))


def _alert_rules(file: ConfigFile, path: Path | None) -> Path | None:
    """`[board] alert_rules`, refused when it names no file: else a moved file would fail every alert park. It is read
    from `linked_folder`, so a link above the config, which a deploy moves to a new release, is followed again at each
    read."""
    name = file.board.get("alert_rules")
    if not name:
        return None
    found = (linked_folder(path) if path else Path.cwd()) / name
    if not found.is_file():
        raise ConfigError(f"board: alert_rules {found} does not exist")
    return found


def _harnesses(file: ConfigFile, path: Path | None) -> Harnesses | None:
    if file.harnesses_file:
        if not (found := _folder(path) / file.harnesses_file).is_file():
            raise ConfigError(f"harnesses_file {found} does not exist")
        return load_harnesses(found)
    return None


#: The `[board]` keys the policy DB replaced, each as the config spells it.
_RETIRED_POLICY = {"guards": "[[board.guards]]", "rules": "[[board.rules]]"}


def _cells(board: dict[str, Any], table: str, holds: str) -> Iterator[tuple[str, object]]:
    """Each `(kind.size, value)` of the `[board]` table `table`, refusing a size no task takes and a non-table."""
    sizes = set(map(str, ALLOWED["size"]))
    by_kind = board.get(table, {})
    if not isinstance(by_kind, dict):
        raise ConfigError(f"board: {table} must be a table of kind to sizes")
    for kind, cells in by_kind.items():
        if not isinstance(cells, dict):
            raise ConfigError(f"board: {table}.{kind} must be a table of size to {holds}")
        for size, value in cells.items():
            if size not in sizes:
                raise ConfigError(f"board: {table}.{kind} names size {size!r}: use one of {', '.join(sorted(sizes))}")
            yield f"{kind}.{size}", value


def refuse_unlisted_kinds(board: Mapping[str, Any], kinds: Sequence[str]) -> None:
    """Refuse a `[board]` table of per-kind rows naming a kind `kinds` lacks; with no list to hold them to, none."""
    for table in ("default_profiles", "time_budgets"):
        if kinds and (unlisted := next((kind for kind in board.get(table, {}) if kind not in kinds), None)):
            listed = ", ".join(kinds)
            raise ConfigError(f"board: {table} names kind {unlisted!r}, which the kind list lacks: use one of {listed}")


def _time_budgets(board: dict[str, Any]) -> None:
    """Refuse a `[board.time_budgets]` cell whose size no task takes, or that is not a positive number of minutes."""
    for cell, minutes in _cells(board, "time_budgets", "minutes"):
        if isinstance(minutes, bool) or not isinstance(minutes, int | float) or not 0 < minutes < math.inf:
            raise ConfigError(f"board: time_budgets.{cell} is {minutes!r}: use a positive number of minutes")


def _default_profiles(board: dict[str, Any], harnesses: Harnesses | None) -> None:
    """Refuse a `[board.default_profiles]` cell whose size no task takes, whose model or effort is outside its set,
    or which no harness offers."""
    offered = harnesses.offered() if harnesses else None
    for where, cell in _cells(board, "default_profiles", "cell"):
        if not isinstance(cell, dict) or cell.keys() != {"model", "effort"}:
            raise ConfigError(f"board: default_profiles.{where} must be a table of `model` and `effort`")
        for name, value in cell.items():
            if isinstance(value, str):
                cell[name] = value = spelled(value, map(str, ALLOWED[name]))
            if value not in ALLOWED[name]:
                allowed = ", ".join(map(str, ALLOWED[name]))
                raise ConfigError(f"board: default_profiles.{where}.{name} is {value!r}: use one of {allowed}")
        agent = (cell["model"], cell["effort"])
        if offered is not None and agent not in offered:
            raise ConfigError(f"board: default_profiles.{where} names {' '.join(agent)!r}, which no harness offers")


def _board(table: dict[str, Any]) -> dict[str, Any]:
    """The `[board]` table without `[board.actor]`."""
    board = {key: value for key, value in table.items() if key != "actor"}
    if declared := [spelled for key, spelled in _RETIRED_POLICY.items() if key in board]:
        raise ConfigError(
            f"board: {', '.join(declared)} no longer read: board policy lives in the policy DB "
            "(`POST /api/v1/policies` creates one, `PATCH /api/v1/policies/<name>` edits it)"
        )
    return board


#: The release that removes the deprecated keys; until then a config that sets one loads.
_REMOVED_IN = "0.7.0"
_DEPRECATED_BRIDGE = ("resume", "end", "restart", "pause", "unpause")
_DEPRECATED_SCHEDULER = (
    "verify_lane",
    "verify_model",
    "verify_effort",
    "unsized_points",
    "tier_weights",
    "priority_matrix",
    "session_limits",
    "state_dir",
)


def _without_deprecated(raw: dict[str, Any]) -> dict[str, Any]:
    """`raw` without the deprecated keys, warning for each one it set; a table of the wrong shape is left to be refused."""

    def drop(table: Any, where: str, *keys: str) -> Any:
        if not isinstance(table, dict):
            return table
        for key in keys:
            if key in table:
                logger.warning("%s%s is deprecated and ignored; release %s removes it", where, key, _REMOVED_IN)
        return {name: value for name, value in table.items() if name not in keys}

    kept = drop(raw, "", "mode", "reload_port", "level")
    if "board" in kept:
        kept["board"] = drop(kept["board"], "[board].", "type")
    if isinstance(board := kept.get("board"), dict) and "actor" in board:
        kept["board"] = board | {"actor": drop(board["actor"], "[board.actor].", "gitmodules", "branches")}
    if "bridge" in kept:
        kept["bridge"] = drop(kept["bridge"], "[bridge].", *_DEPRECATED_BRIDGE)
    if "scheduler" in kept:
        kept["scheduler"] = drop(kept["scheduler"], "[scheduler].", *_DEPRECATED_SCHEDULER)
    if isinstance(kept.get("repos"), list):
        kept["repos"] = [drop(table, "[[repos]].", "applied_by") for table in kept["repos"]]
    return kept


def _distinct_listeners(config: Config) -> None:
    """Refuse a config in which two of `serve`'s listeners resolve to one host:port, defaults included; `0.0.0.0` is
    every host."""
    listeners = {"top level": (config.host, config.port)}
    if config.receiver_address:
        listeners["intake receiver"] = config.receiver_address
    listeners["[bridge]"] = ("127.0.0.1", config.bridge.port)
    if config.bridge.mcp_listen_port:
        listeners["[bridge] mcp_listen_port"] = ("127.0.0.1", config.bridge.mcp_listen_port)
    if config.bridge.remote_mcp_port:
        listeners["[bridge] remote_mcp_port"] = ("127.0.0.1", config.bridge.remote_mcp_port)
    if config.github and config.bridge.github_listen_port:
        listeners["[bridge] github_listen_port"] = (config.github.host, config.bridge.github_listen_port)
    if config.contexts_metrics_address:
        listeners["[bridge] contexts_metrics_port"] = config.contexts_metrics_address
    for (first, (one, taken)), (table, (host, port)) in combinations(listeners.items(), 2):
        if port == taken and (host == one or "0.0.0.0" in (host, one)):
            raise ConfigError(f"{first} and {table} both listen on {host}:{port}; give one another port")


def _accounts(file: ConfigFile, path: Path | None) -> tuple[Account, ...]:
    """The `[[accounts]]`, a relative path of theirs taken from beside the config file."""
    base = _folder(path)

    def beside(name: str) -> str:
        return str(base / Path(name).expanduser()) if name else ""

    return tuple(
        Account(
            **table.model_dump(exclude={"socket_path", "ssh_key"}),
            socket_path=beside(table.socket_path),
            ssh_key=beside(table.ssh_key),
        )
        for table in file.accounts
    )


def load(path: Path | None, *, adapters: bool = True, named: Path | None = None) -> Config:
    """The config in `path`, or the defaults when there is none. `named` is `path` before its links were resolved.

    The `github` and `claude_code` adapters come from the enabled rows of the store `database_url` names; a caller that
    reads none of them passes `adapters=False` and never opens the store."""
    raw = tomllib.loads(path.read_text()) if path else {}
    for table in ("github", "claude_code"):
        if table in raw:
            raise ConfigError(
                f"[{table}] removed: adapters are configured through the Admin API, "
                f"PATCH /api/v1/admin/adapters/{table}, or `starpulse init --adapter`; delete the table",
                [table],
            )
    for key in ("producers", "webhook_producer"):
        if key in raw:
            raise ConfigError(
                f"{key} removed: name each adapter's token_env and machines in its settings, "
                "PATCH /api/v1/admin/adapters/{name}; delete it",
                [key],
            )
    if "views" in raw:
        raise ConfigError("[[views]] removed: declare Views under `views:` in the Board file (board.yaml)", ["views"])
    if "triggers" in raw:
        raise ConfigError("[[triggers]] removed in 0.4: start runs from your orchestrator", ["triggers"])
    from_variable = os.environ.get(variable("terminal"))
    if "terminal" in raw or from_variable:
        name = "terminal" if "terminal" in raw else variable("terminal")
        raise ConfigError(
            f"{name} removed: name each account's multiplexer in its `adapter`, under [[accounts]] "
            "(`herdr` with `socket_path`, or `ssh` with `ssh_host`); delete it",
            [name],
        )
    for key in raw:
        if key.startswith("event_log_"):
            raise ConfigError(f"{key} removed: no events table is kept to prune or archive", [key])
    try:
        written = overlay(_without_deprecated(raw), os.environ)
        file = _file(written)
    except ValidationError as exc:
        raise _refusal(exc) from exc
    if file.harness not in ADAPTERS:
        raise ConfigError(f"harness {file.harness} is not an adapter: use one of {', '.join(ADAPTERS)}", ["harness"])
    _refuse_left_behind(file, path)  # before anything opens the store, which would create an empty one
    board = _board(file.board)
    harnesses = _harnesses(file, path)
    _default_profiles(board, harnesses)
    _time_budgets(board)
    rows = _adapters(file, path) if adapters else {}
    project = _project(file.project)
    senders = _senders(rows)
    config = Config(
        tuple(_instance(table, _folder(path)) for table in file.runs),
        harnesses,
        validation_profile=_folder(path) / file.validation_profile_file if file.validation_profile_file else None,
        board=board,
        database_url=file.database_url,
        source_rules=tuple((rule.match, rule.producer, rule.key) for rule in file.store.source_rules)
        if file.store
        else (),
        faro_url=file.faro_url,
        task_search_url=file.task_search_url,
        producers=senders,
        start_sessions=file.start_sessions,
        start_stored_adapters=file.start_stored_adapters,
        overlapping_rules=file.overlapping_rules,
        alert_owner_prefix=file.alert_owner_prefix,
        repos=_repos(file.repos),
        accounts=_accounts(file, path),
        ci=tuple(file.ci.states) if file.ci is not None else (),
        scheduler=_scheduler(file.scheduler),
        analytics=_analytics(file.analytics),
        release=_release(file),
        task_actor="actor" in file.board,
        board_repo=file.board.get("actor", {}).get("repo"),
        merge_label=file.board.get("actor", {}).get("merge_label"),
        alert_rules=_alert_rules(file, named or path),
        owner_source=file.board.get("actor", {}).get("owner_source", ""),
        sequences=_sequences(file.sequences),
        awaits=tuple(file.awaits or ()),
        account_room_alert=file.account_room_alert,
        board_fault_deploy=file.board_fault_deploy,
        project=project,
        session=SessionLimits(**file.session.model_dump()),
        workspace=WorkspaceSettings(file.workspace.kind, tuple(file.workspace.make), tuple(file.workspace.remove)),
        claude_code=_claude_code(_hosted(rows.get("claude_code"))),
        github=_github(_hosted(rows.get("github"))),
        producer_intakes=_producer_intakes(rows),
        bridge=Bridge(
            file.bridge.port,
            file.bridge.store_dir,
            file.bridge.board,
            # An empty table skips the call, so a test loading a config without one never runs the bridge's rules.
            parse_rules({kind: rules.model_dump() for kind, rules in file.bridge.subscriptions.items()})
            if file.bridge.subscriptions
            else {},
            file.bridge.sessions_dir,
            {topic: tuple(table.requires) for topic, table in file.bridge.topics.items()},
            {lane: tuple(writers) for lane, writers in file.bridge.quiet_moves.items()},
            tuple(file.bridge.quiet_checks),
            file.bridge.mcp_listen_port,
            file.bridge.github_listen_port,
            file.bridge.contexts_metrics_port,
            file.bridge.remote_mcp_port,
        ),
        github_token_env=file.github_token_env,
        webhook_producer="grafana" if file.webhook_token_env and any(s.name == "grafana" for s in senders) else None,
        webhook_token_env=file.webhook_token_env,
        pull_requests=file.pull_requests,
        worker_memory=_worker_memory(file),
        tls=_tls(file, path),
        host=file.host,
        writers=tuple(file.writers),
        port=file.port,
        harness=file.harness,
    )
    _distinct_listeners(config)
    return config
