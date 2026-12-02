"""The shape of `starpulse.toml`, declared once: its keys, types, defaults and what each does.

`config.load` takes its key sets and defaults from these models, and `config_reference` renders the settings reference
in `docs/serving.md` from their JSON Schema, so a key added here shows up in the doc and a key the doc names is a key
the loader accepts. A table another module parses (`[board]`, `[scheduler]`, ...) is a free-form mapping here, with a
description that says where its keys are documented. The loader validates the file against these models, strictly (no
coercion), and refuses the first violation as one line naming its key; a check that needs an import or a file stays in
`config.load`.
"""

from pathlib import PurePosixPath
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, IPvAnyNetwork, StringConstraints, field_validator, model_validator

from starpulse.board.model.adapter_types import ADAPTER_CONTEXTS
from starpulse.bridge.reach import parse_reach
from starpulse.bridge.subjects import token
from starpulse.bridge.subscriptions import parse_rules
from starpulse.contracts import task_graphql
from starpulse.runtime.nats_server import DEFAULT_RESUME
from starpulse.sessions.harness import DEFAULT as DEFAULT_HARNESS
from starpulse.views.model.writers import DEFAULT_WRITERS

#: An environment variable's name: the setting holds the name, never the value.
EnvName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]

#: The (soft, hard) memory limit in megabytes of each child `serve` supervises when `worker_memory` does not name one: the
#: Page API, whose telemetry window grows with the signals it holds, the `pulls` worker that runs the task actor beside
#: its own read-model replica, and the one `contexts` worker that runs every other background context as a thread.
WORKER_MEMORY_MB = {"api": (4096, 8192), "contexts": (1536, 3072), "pulls": (1024, 2048)}

#: The per-context `[worker_memory]` keys `serve` once took, one for each child it supervised.
_RETIRED_MEMORY = frozenset(
    {"scheduler", "runs", "flow-metrics", "search", "board", *ADAPTER_CONTEXTS, "temporal"}
)

#: A phase id in a `[sequences]` table: lowercase words joined by `_` or `-`.
PhaseId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9]*([_-][a-z0-9]+)*$")]
#: A non-empty text item of a list.
Text = Annotated[str, StringConstraints(min_length=1)]


def _repeated(names: list[str]) -> str | None:
    """The first name listed more than once, or None."""
    return next((name for at, name in enumerate(names) if name in names[:at]), None)


def memory_limit(context: str, table: MemoryFile) -> tuple[int, int]:
    """The (soft, hard) megabytes `table` sets over the packaged limit of its context."""
    soft, hard = WORKER_MEMORY_MB[context]
    return (soft if table.soft_mb is None else table.soft_mb, hard if table.hard_mb is None else table.hard_mb)


class _Table(BaseModel):
    """A config table: a key it does not declare is refused, and a value of the wrong type is not coerced to it."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class CommitFile(_Table):
    """The `[runs.commit]` table."""

    model_config = ConfigDict(title="[runs.commit]")

    after: EnvName | None = Field(
        default=None, description="The merge commit the run applies: pairs the run with that merge."
    )
    before: EnvName | None = Field(default=None, description="The commit before it.")
    force: EnvName | None = Field(default=None, description="The parameter that marks a forced run.")
    task: EnvName | None = Field(
        default=None,
        description="The task a run is for: pairs a run with a task's entry into a lane (any Board event but MERGED).",
    )


class RunsInstanceFile(_Table):
    """One `[[runs]]` table."""

    model_config = ConfigDict(title="[[runs]]")

    name: str = Field(
        min_length=1,
        pattern=r"^[^/]+$",
        description="The instance's name, unique; its workflows are drawn as `<name>/<workflow>`.",
    )
    type: str = Field(
        description=(
            "The runs adapter: a module under `starpulse` or the dotted path of "
            "one an installed package provides. It offers `follow(url, runs, log)`, and optionally "
            "`declared_params(url, workflow)`, the parameter names a workflow declares, which "
            "`doctor` reads. See Runs adapters for what a built-in adapter reads and serves."
        ),
    )
    url: str = Field(
        description=(
            "What the adapter reads. A built-in adapter is an opt-in worker: `serve`'s `contexts` child runs it "
            "as a thread, or you run `starpulse worker <adapter> --config <this file>`, and, with it down or not yet started, the page shows "
            'this instance with the error "the <adapter> worker has not reported" or "last reported Ns ago" (its '
            "beat is older than 60s)."
        ),
    )
    domains: dict[str, list[str] | dict[str, list[str]]] = Field(
        default={},
        description=(
            "How the page groups this instance's workflows: each domain is a list of workflow names, or a table of "
            "process name to workflow list."
        ),
    )
    start_url: str | None = Field(
        default=None,
        description="Where this instance's runner starts a run; the jobs page's Run in <runner> link opens it.",
    )
    commit: CommitFile | None = Field(
        default=None,
        description=(
            "The run parameters that carry what a run applies, so the Ledger pairs a run with its merge for certain. "
            "Each key names a parameter; a key left out is a parameter this instance has none of."
        ),
    )

    @model_validator(mode="after")
    def _workflows_once(self) -> RunsInstanceFile:
        for domain, value in self.domains.items():
            if isinstance(value, dict):
                workflows = [w for ws in value.values() for w in ws]
                if repeated := _repeated(workflows):
                    raise ValueError(
                        f"runs instance {self.name}: workflow {repeated!r} listed twice (duplicate) in the processes "
                        f"under {domain!r}"
                    )
        return self


class ViewFile(_Table):
    """One `[[views]]` table."""

    model_config = ConfigDict(title="[[views]]")

    name: str = Field(min_length=1, pattern=r"^[^/]+$", description="The view's name, which `GET /api/views/<name>` reads its document by; unique.")
    query: str = Field(
        description=(
            "The one GraphQL document the view runs at `/graphql`: a fragment of the fields its card reads and a "
            "named query for the first load. Config load parses it and validates it against the task schema "
            "(`schemas/tasks.graphql`); the operation names label `/graphql`'s request metrics."
        )
    )

    @field_validator("query")
    @classmethod
    def _query_runs(cls, query: str) -> str:
        if (refused := task_graphql.refusal(query)) is not None:
            raise ValueError(refused)
        return query


class ProducerFile(_Table):
    """One `[[producers]]` table."""

    model_config = ConfigDict(title="[[producers]]")

    name: str = Field(
        min_length=1,
        pattern=r"^[^/]+$",
        description="The CloudEvents `source` its events carry; unique.",
    )
    token_env: EnvName = Field(
        description="The environment variable holding its bearer token, never the token; no two producers share one."
    )
    machines: list[str] = Field(
        default=[],
        description="The drawn machines it may write; leave out with `actors` for a producer that only reports runs.",
    )
    actors: list[str] = Field(default=[], description="The actors it may write as.")
    adapter: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "A run adapter type whose own status labels its Step events carry, read through that adapter's `status_of`."
        ),
    )

    @field_validator("machines", "actors")
    @classmethod
    def _named(cls, names: list[str]) -> list[str]:
        if not names or not all(names):
            raise ValueError("must be a non-empty list of text")
        return names


class RepoFile(_Table):
    """One `[[repos]]` table."""

    model_config = ConfigDict(title="[[repos]]")

    name: str = Field(
        min_length=1,
        pattern=r"^[^/]+$",
        description="The repository as its pull request links spell it.",
    )
    path: str = Field(
        min_length=1, description="Where the parent holds the repository as a submodule: relative, inside the parent."
    )
    applied_by: Literal["pin-bump"] = Field(description="How its merges are applied; only `pin-bump`.")

    @field_validator("path")
    @classmethod
    def _inside_parent(cls, path: str) -> str:
        if PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts:
            raise ValueError("path must be a relative path inside the parent repository")
        return path


class MemoryFile(_Table):
    """One `[worker_memory.<context>]` table."""

    model_config = ConfigDict(title="[worker_memory.<context>]")

    soft_mb: int | None = Field(
        default=None,
        ge=1,
        description="Past this the child is replaced: the old one stops, then a new one starts (the Page API starts its replacement first).",
    )
    hard_mb: int | None = Field(
        default=None, ge=1, description="Past this the child is killed and restarted. Above `soft_mb`."
    )


class SubscriptionRulesFile(_Table):
    """The `[bridge.subscriptions.<kind>]` table."""

    claim: list[str] = Field(
        default_factory=list,
        description=(
            "Subjects a session subscribes to when it claims a task of this kind, relative to the board and with the "
            "task as `{task}`: `task.{task}.>`."
        ),
    )
    pr_opened: list[str] = Field(
        default_factory=list,
        description=(
            "Subjects the session holding the task adds when a pull request of the task opens, with `{task}` and the "
            "number `{pr}`: `pr.{pr}.>`."
        ),
    )


class IncidentReachFile(_Table):
    """The `[bridge.incidents.<type>]` table."""

    kinds: list[str] = Field(
        default_factory=list, description="Reach a held task whose `kind` field is any of these (`execute`)."
    )
    areas: list[str] = Field(
        default_factory=list, description="Reach a held task with any of these `area-*` labels (`starpulse`)."
    )


class IncidentSituationFile(_Table):
    """The `[bridge.situations.<name>]` table."""

    type: str = Field(description="The incident type a producer's open of this situation makes (`ci`).")
    kinds: list[str] = Field(
        default_factory=list, description="Reach a held task whose `kind` field is any of these, instead of the type's."
    )
    areas: list[str] = Field(
        default_factory=list, description="Reach a held task with any of these `area-*` labels, instead of the type's."
    )


class BridgeFile(_Table):
    """The `[bridge]` table."""

    model_config = ConfigDict(title="[bridge]")

    enabled: bool = Field(
        default=True,
        description=(
            "`serve` supervises a `nats-server` (the official release, checked against its pinned checksum) "
            "on `127.0.0.1` with JetStream on, as its `nats` child; false: none starts. A change restarts `serve`."
        ),
    )
    port: int = Field(default=4222, ge=1, le=65535, description="The port the server listens on, on localhost only.")
    store_dir: str | None = Field(
        default=None,
        description="Where JetStream keeps its streams. Default: `starpulse-nats` beside the config.",
    )
    sessions_dir: str | None = Field(
        default=None,
        description=(
            "Where `starpulse subscribe` and `starpulse register` record each session's inbox socket and token, and "
            "where `serve` reads them. Default: `starpulse-sessions` beside the config, which a CLI run from "
            "another checkout than the served one does not share; name a state path when they differ."
        ),
    )
    board: str = Field(
        default="trantor",
        pattern=r"^[A-Za-z0-9_-]+$",
        description="The `<board>` token of the subjects the bridge publishes, `starpulse.<board>.<entity>.<id>.<event>`.",
    )
    subscriptions: dict[str, SubscriptionRulesFile] = Field(
        default_factory=dict,
        description=(
            "The subjects a session subscribes to, by the `kind` field of the task it holds, "
            "`[bridge.subscriptions.<kind>]`. A kind with no table subscribes to nothing; a session leaving the task "
            "drops the task's subjects."
        ),
    )

    incidents: dict[str, IncidentReachFile] = Field(
        default_factory=dict,
        description=(
            "The sessions `starpulse incident open <type> <key>` makes wait on its owner task, by incident type, "
            "`[bridge.incidents.<type>]`. Each table declares at least one of `kinds` and `areas`, and a task "
            "must match every one declared; a type with no table reaches none."
        ),
    )

    situations: dict[str, IncidentSituationFile] = Field(
        default_factory=dict,
        description=(
            "The incidents a producer may open through the CloudEvents ingest (an `IncidentOpen` event naming one in "
            "`data.situation`), by situation name, `[bridge.situations.<name>]`: its incident `type`, which is also "
            "its key's source, and optionally `kinds` and `areas` that replace the type's reach. The name is the "
            "incident's key. An event naming any other situation is refused."
        ),
    )

    quiet_moves: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "The lane moves a session's consumer acks without notifying the session, by destination lane: "
            '`review = ["starpulse/task-actor"]` quiets the task actor\'s moves into Review. Each value names '
            "writers as the move's `actor` records them, or `self` for a move the receiving session wrote itself. "
            "A lane with no entry notifies every move, and the published subjects are unchanged."
        ),
    )

    resume: list[str] = Field(
        default_factory=lambda: list(DEFAULT_RESUME),
        min_length=1,
        description=(
            "The command that resumes a session that has ended when an event on its subjects arrives, ending in the "
            "flag that takes the session id; the id and the events follow it as arguments. `{session}` and `{cwd}` in "
            "an element are replaced by the session's id and working directory, and the command runs in that directory."
        ),
    )

    end: list[str] = Field(
        default_factory=list,
        description=(
            "The command the task actor runs when a task enters a lane `end_lanes` names, and again each time the "
            "task's holder settles or ends while the task still sits in one; `{task}` in an element is replaced by the "
            "task id. It ends the task's idle session, so it should return at once rather than wait on the end. "
            "Empty runs none."
        ),
    )
    end_lanes: list[str] = Field(
        default_factory=list,
        description="The lane ids a task's entry runs `end` for, such as `done` or `archived`. Empty runs none.",
    )

    @field_validator("incidents")
    @classmethod
    def _incidents_declare_a_reach(cls, value: dict[str, IncidentReachFile]) -> dict[str, IncidentReachFile]:
        if unmatchable := [kind for kind in value if kind != token(kind)]:
            raise ValueError(
                f"incidents {unmatchable} are not subject tokens, so the CLI's normalized type never matches them"
            )
        parse_reach({kind: reach.model_dump() for kind, reach in value.items()})
        return value

    @model_validator(mode="after")
    def _situations_open_a_reaching_incident(self) -> Self:
        for name, situation in self.situations.items():
            if name != token(name) or situation.type != token(situation.type):
                raise ValueError(f"situations.{name} and its type must be subject tokens (letters, digits, `_`, `-`)")
            if not (situation.kinds or situation.areas or situation.type in self.incidents):
                raise ValueError(f"situations.{name} declares no kinds or areas and incidents.{situation.type} is absent")
        return self

    @field_validator("subscriptions")
    @classmethod
    def _rules_name_known_values(cls, value: dict[str, SubscriptionRulesFile]) -> dict[str, SubscriptionRulesFile]:
        parse_rules({kind: rules.model_dump() for kind, rules in value.items()})
        return value


class ReleaseFile(_Table):
    """The `[release]` table."""

    model_config = ConfigDict(title="[release]")

    settle: Literal["pin-bump", "release"] | None = Field(
        default=None,
        description=(
            "When a dependency counts as settled; left out, it settles when its task is Done. `pin-bump`: a "
            "dependency citing a pull request in a `[[repos]]` repository settles only once the parent pins its "
            "merge commit. `release`: a dependency citing a pull request in `repo` settles only once the running "
            "build contains its merge commit."
        ),
    )
    repo: str | None = Field(
        default=None, description='`settle = "release"` only: the repository the running build is released from.'
    )

    @model_validator(mode="after")
    def _repo_fits_settle(self) -> ReleaseFile:
        if self.settle == "release" and not self.repo:
            raise ValueError('settle = "release" needs repo, the repository the running build comes from')
        if self.repo is not None and self.settle != "release":
            raise ValueError('repo is only for settle = "release"')
        return self


class CiFile(_Table):
    """The `[ci]` table."""

    model_config = ConfigDict(title="[ci]")

    states: list[Text] = Field(
        min_length=1,
        description=(
            "The Board state ids the shipped `ci` machine is attached to as a sub-flow; one the Board lacks is "
            "refused. StarPulse ships one `ci` machine, which GitHub moves and StarPulse only observes (its `source` "
            "is GitHub). With `gh` available, each task with a PR is one agent in that flow, and its trail is the "
            "PR's pushes, check results, re-runs, conflicts, rebases, merge and close, read from GitHub every minute and "
            "kept in the event log (`machine:events`)."
        ),
    )


class ConfigFile(_Table):
    """The whole `starpulse.toml`."""

    model_config = ConfigDict(title="Top level")

    database_url: str | None = Field(
        default=None,
        description=(
            "The SQLAlchemy URL of the history store; unset, `starpulse-history.sqlite` beside the config. The "
            "credentials never live here; they come from the driver's environment, such as `PGPASSWORD`."
        ),
    )
    event_log_retention_days: int = Field(
        default=7,
        ge=1,
        description=(
            "How long `serve` keeps the event log's rows: `starpulse event-log prune` (a daily job) prunes older ones, so the "
            "table, a SQLite file and every reader's replay at boot stay bounded. A reader that was down longer than this "
            "resumes at the oldest kept row. The `machine:events` "
            "stream is exempt: the prune never deletes it, because a read-model rebuild refolds every machine's tasks "
            "from it. Its first run also puts the archived rows of that stream back at their archived "
            "`id`, once. A whole number of days."
        ),
    )
    event_log_archive_dir: str = Field(
        default="starpulse-archive",
        min_length=1,
        description=(
            "Where `starpulse event-log prune` writes each row it prunes, before it deletes the row (see Event log "
            "archive): a directory, relative to this file unless absolute."
        ),
    )
    worker_memory: dict[Literal["api", "contexts"], MemoryFile] = Field(
        default={},
        description=(
            "The memory limits (proportional size on Linux, resident size on macOS) `serve` holds its two worker "
            "children to, in megabytes (see Worker processes), set as `[worker_memory.api]` and `[worker_memory.contexts]` "
            "with either key left out. "
            "Past `soft_mb` it replaces the child, past `hard_mb` it kills and restarts it. Defaults, soft/hard: "
            + ", ".join(f"`{context}` {soft}/{hard}" for context, (soft, hard) in WORKER_MEMORY_MB.items())
            + "."
        ),
    )

    @field_validator("worker_memory", mode="before")
    @classmethod
    def _no_retired_child(cls, memory: Any) -> Any:
        if isinstance(memory, dict) and (retired := sorted(memory.keys() & _RETIRED_MEMORY)):
            raise ValueError(
                f"{retired[0]} no longer has a process of its own; set [worker_memory.contexts], the limit of the one "
                "process that runs every background context"
            )
        return memory

    mode: Literal["ic"] = Field(default="ic", description="`ic`, the one value: one person on one machine.")
    host: str = Field(
        default="127.0.0.1",
        min_length=1,
        description=(
            "The address `serve` and `worker api` listen on; the default answers this machine only, and `0.0.0.0` "
            "answers the network. The `--host` flag overrides it."
        ),
    )
    port: int = Field(
        default=8766, ge=1, le=65535, description=(
            "The port `serve` listens on. The `--port` flag overrides it. A `[github]`, `[claude_code]` or enabled "
            "`[bridge]` listener on the same host and port is refused at load."
        ),
    )
    reload_port: int = Field(
        default=8768, ge=1, le=65535, description=(
            "The loopback port `serve` answers `POST /reload` on and `starpulse reload` calls, read from the same "
            "config. Give each config on one machine its own; a port another listener holds stops `serve` at start."
        ),
    )
    writers: list[IPvAnyNetwork] = Field(
        default=list(DEFAULT_WRITERS),
        validate_default=True,
        description=(
            "The networks a write may come from (CIDR), judged by the last `X-Forwarded-For` entry behind a "
            "loopback proxy; any other source is 403. No write takes a token, so leave out any network that runs "
            "code you do not trust, such as a CI runner's. The default is loopback and the RFC 1918 ranges."
        ),
    )
    tls_cert: str | None = Field(
        default=None,
        description="The TLS certificate, relative to this file's directory; set with `tls_key`, else both unset.",
    )
    tls_key: str | None = Field(
        default=None, description="The TLS private key, relative to this file's directory; set with `tls_cert`."
    )
    session_start_url: str | None = Field(
        default=None,
        description=(
            "The session-start service a started task is sent to (`POST <url>/start/TASK-N?harness=&mode=`); unset: "
            "nothing can be started."
        ),
    )
    harness: str = Field(
        default=DEFAULT_HARNESS,
        description="The harness adapter a session runs in: its session records, transcripts and inbox sockets are read through it. `claude` is the only one that ships.",
    )
    harnesses_file: str | None = Field(
        default=None,
        description="A file, relative to this one, that declares the tiers and per-harness models.",
    )
    pull_requests: bool = Field(
        default=True,
        description=(
            "`serve` keeps a pull request store, current from the lifecycle events and GitHub's webhook deliveries, "
            "that the task detail's `prs`, the `pull` query, the `ci` trail and `[release]` read. false never updates it: no event is applied, "
            "tasks carry no PR state, and those answer only from rows the database already holds. Set it on a second instance beside one that reads the same repositories, so "
            "one store is kept."
        ),
    )
    webhook_producer: Text | None = Field(
        default=None,
        description=(
            "The `[[producers]]` name `POST /intake/grafana` saves each notice under, once the bearer token "
            "`webhook_token_env` names matches: one `NOTICE_RECEIVED` event of the `alert-notice` machine, answered 202 "
            "with no command run. 503 when the log took nothing, so the sender retries. 404 when this is unset. Needs "
            "`webhook_token_env` and the producer's `alert-notice` machine."
        ),
    )
    webhook_token_env: EnvName | None = Field(
        default=None,
        description="The environment variable holding the bearer token `POST /intake/grafana` requires; the value is the name, never the token.",
    )
    github_token_env: EnvName | None = Field(
        default=None,
        description=(
            "The name of an environment variable holding a GitHub token. `serve` exports its value as `GITHUB_TOKEN` "
            "and `GH_TOKEN` before it starts any worker, so the GitHub reads and the child processes sign in with it; unset, "
            "or naming an unset variable, leaves both as they were. The value is the name, never the token."
        ),
    )
    take_over_command: list[Text] | None = Field(
        default=None,
        min_length=1,
        description=(
            "The command `PUT /api/tasks/{id}` with `interactive: true` runs, as an argv: StarPulse appends the task id "
            "and the command asks the task's workflow engine to flip that task's workflow "
            "to interactive, so it types nothing more into the task's session. Exit 0: sent (200). Exit 1: the "
            "task has no running workflow (409). Any other exit: an error, with the command's stderr. 404 when this "
            "is unset. The command is the only place a workflow engine appears."
        ),
    )
    runs: list[RunsInstanceFile] = Field(default=[], description="One instance of a runs adapter per `[[runs]]` table.")
    producers: list[ProducerFile] = Field(
        default=[],
        description=(
            "A system that posts machine events as CloudEvents (see docs/sources.md, Post machine events as "
            "CloudEvents). The Connect `starpulse.v1.CloudEventsIngest` answers 404 "
            "until one is declared. A producer writes only the machines and actors listed here."
        ),
    )
    views: list[ViewFile] = Field(
        default=[], description="One view per `[[views]]` table: the GraphQL document its page runs at `/graphql`."
    )
    repos: list[RepoFile] = Field(
        default=[],
        description=("A repository whose merges apply through the parent's pin bump rather than a run of their own."),
    )
    ci: CiFile | None = Field(
        default=None, description="Draws each task's pull-request CI as a sub-flow of these Board states."
    )
    release: ReleaseFile | None = Field(
        default=None,
        description=(
            "Releases Waiting tasks natively. With the table present, `serve` moves a Waiting task to Ready once "
            "every task it depends on is Done (see Release); with no `[release]` table it releases none. The board "
            "must edit tasks and draw `waiting` and `ready` lanes, else `serve` refuses to start."
        ),
    )
    board: dict[str, Any] = Field(
        default={},
        description=(
            "The board: `type` is `native` (the only board, no outside module), and the rest of the table is that "
            "board's settings, shown in the Board examples above. With no `[board]` table the view draws its own "
            'Markdown board, `type = "native"`.'
        ),
    )
    level: dict[str, Any] | None = Field(
        default=None, description="The flow graph drawn above the Board (`starpulse.flow_metrics.model.level`)."
    )
    scheduler: dict[str, Any] | None = Field(
        default=None, description="The scheduler's policy; every key is optional (see Scheduler)."
    )
    analytics: dict[str, Any] | None = Field(
        default=None,
        description="What harness telemetry is read against (see docs/sources.md).",
    )
    search: dict[str, Any] | None = Field(
        default=None, description="Ranks search by meaning as well as by words (see `search` in docs/cli.md)."
    )
    project: dict[str, Any] | None = Field(
        default=None, description="The project's own command line for each step a shipped skill names."
    )
    sequences: dict[str, Annotated[list[PhaseId], Field(min_length=1)]] | None = Field(
        default=None,
        description=(
            "The phases a task goes through, in order, keyed by task type (`story`, `bug`), with `default` for a "
            "type it does not name. A lifecycle machine link that lists `routes` sends a task to the route its "
            "sequence names next."
        ),
    )
    awaits: list[PhaseId] | None = Field(
        default=None,
        description=(
            "The lifecycle machines whose unfinished placement of a task ends in an event, so a session that settles "
            "meanwhile is not resumed: a link's lens in the phase it runs, or a machine with no link until it ends."
        ),
    )
    account_room_alert: str | None = Field(
        default=None,
        description=(
            "The name of the alert that fires while no account has room to start a session. The scheduler starts "
            "nothing while that alert's latest event is `firing` and wakes on `resolved`; unset, it never waits for room."
        ),
    )
    claude_code: dict[str, Any] | None = Field(
        default=None,
        description="Runs the Claude Code OTLP adapter in the `contexts` child, listening on `host`:`port` (see docs/sources.md).",
    )
    github: dict[str, Any] | None = Field(
        default=None,
        description="Runs the GitHub intake listener in the `contexts` child: it saves each signed webhook delivery to the `github_inbox` table before it answers (see docs/sources.md).",
    )
    bridge: BridgeFile = Field(
        default_factory=BridgeFile,
        description="The NATS bridge's server that `serve` supervises unless `enabled = false` (see The NATS server).",
    )
    sweeper: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Sets the sweeper's pass `interval_s` (default 3600) and declares its kinds (`[[sweeper.kinds]]`) and "
            "housekeeping (`[[sweeper.housekeeping]]`) as commands, each with a `name`, a `command` argv and an "
            "optional `timeout_s`; a kind prints its correction count (see docs/serving.md)."
        ),
    )

    @field_validator("board")
    @classmethod
    def _actor_takes_only_repo(cls, board: dict[str, Any]) -> dict[str, Any]:
        actor = board.get("actor")
        if "actor" in board and not isinstance(actor, dict):
            raise ValueError("actor must be a [board.actor] table")
        if actor:
            unknown = sorted(actor.keys() - {"owner_source", "repo", "gitmodules"})
            if unknown:
                raise ValueError(
                    f"the [board.actor] table takes only owner_source, repo and gitmodules, not {', '.join(unknown)}"
                )
            for key in ("owner_source", "repo", "gitmodules"):
                if not isinstance(actor.get(key, ""), str):
                    raise ValueError(f"{key} must be text")
        return board

    @model_validator(mode="after")
    def _tables_agree(self) -> ConfigFile:
        if self.webhook_producer and not self.webhook_token_env:
            raise ValueError("webhook_producer needs webhook_token_env, the variable holding the bearer token")
        if self.webhook_producer and self.webhook_producer not in {p.name for p in self.producers}:
            raise ValueError(f"webhook_producer {self.webhook_producer} is not a [[producers]] name")
        if dup := _repeated([run.name for run in self.runs]):
            raise ValueError(f"runs instance {dup} is configured twice")
        if dup := _repeated([repo.name for repo in self.repos]):
            raise ValueError(f"repos entry {dup} is configured twice")
        if dup := _repeated([producer.name for producer in self.producers]):
            raise ValueError(f"producer {dup} is configured twice")
        if dup := _repeated([view.name for view in self.views]):
            raise ValueError(f"view {dup} is configured twice")
        for at, producer in enumerate(self.producers):
            if shared := next((p for p in self.producers[:at] if p.token_env == producer.token_env), None):
                raise ValueError(
                    f"producers {shared.name} and {producer.name} share token_env {producer.token_env}; each needs its own token"
                )
        if (self.tls_cert is None) != (self.tls_key is None):
            raise ValueError("tls_cert and tls_key are set together")
        if self.release is not None and self.release.settle == "pin-bump" and not self.repos:
            raise ValueError(
                "release: settle = pin-bump needs a [[repos]] entry to say which repositories the parent pins"
            )
        for context, table in self.worker_memory.items():
            soft, hard = memory_limit(context, table)
            if soft >= hard:
                raise ValueError(f"worker_memory.{context}: soft_mb must be below hard_mb")
        for kind, phases in (self.sequences or {}).items():
            if dup := _repeated(phases):
                raise ValueError(f"sequences: {kind}: {dup} is listed twice")
        return self
