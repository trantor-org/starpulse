"""The shape of `starpulse.toml`, declared once: its keys, types, defaults and what each does.

`config.loading.load` takes its key sets and defaults from these models, and `config.reference` renders the settings reference
in `docs/serving.md` from their JSON Schema, so a key added here shows up in the doc and a key the doc names is a key
the loader accepts. A table another module parses (`[board]`, `[scheduler]`, ...) is a free-form mapping here, with a
description that says where its keys are documented. The loader validates the file against these models, strictly (no
coercion), and refuses the first violation as one line naming its key; a check that needs an import or a file stays in
`config.load`.
"""

import re
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    IPvAnyNetwork,
    StringConstraints,
    field_validator,
    model_validator,
)

from starpulse.actor.model.limits import SessionLimits
from starpulse.board.model.adapter_types import ADAPTER_CONTEXTS
from starpulse.bridge.subjects.naming import token
from starpulse.bridge.subjects.subscriptions import parse_rules
from starpulse.contracts.events.adapter_records import RefKind
from starpulse.contracts.tasks.source import PRODUCER_PATTERN
from starpulse.contracts.values.store_values import Dimension
from starpulse.event_log.database.location import sqlite_file
from starpulse.runtime.nats_server.server import DEFAULT_BOARD
from starpulse.sessions.harness import ADAPTERS
from starpulse.sessions.harness import DEFAULT as DEFAULT_HARNESS
from starpulse.sessions.workspace import WorkspaceKind
from starpulse.views.model.writers import DEFAULT_WRITERS

#: An environment variable's name: the setting holds the name, never the value.
EnvName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]

#: The (soft, hard) memory limit in megabytes of each child `serve` supervises when `worker_memory` does not name one: the
#: writer, the Page API, whose telemetry window grows with the signals it holds, the `pulls` worker that runs the task actor beside
#: its own read-model replica, and the one `contexts` worker that runs every other background context as a thread.
WORKER_MEMORY_MB = {"writer": (512, 1024), "api": (4096, 8192), "contexts": (1536, 3072), "pulls": (1024, 2048)}

#: The per-context `[worker_memory]` keys `serve` once took, one for each child it supervised.
_RETIRED_MEMORY = frozenset({"scheduler", "runs", "flow-metrics", "search", "board", *ADAPTER_CONTEXTS, "temporal"})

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


#: The one-value keys of the tables another module parses, by the JSON Schema type each takes: what a variable can set
#: in them. A key that holds a list or a table is not one.
PARSED_VALUES: dict[tuple[str, ...], dict[str, str]] = {
    ("board",): {
        **dict.fromkeys(("path", "machine", "alert_rules", "timezone", "render_approval"), "string"),
        **dict.fromkeys(("cohort_milestone", "one_spec_per_milestone"), "boolean"),
        **dict.fromkeys(("phase_machine", "delivery_phase"), "string"),
    },
    ("board", "actor"): dict.fromkeys(("repo", "merge_label", "owner_source"), "string"),
    ("scheduler",): dict.fromkeys(("lane", "review_lane"), "string"),
    ("scheduler", "limits"): dict.fromkeys(map(str, Dimension), "number"),
    ("analytics",): dict.fromkeys(
        (
            "completion_skill",
            "completion_call",
            "command_runner",
            "eval_attribute",
            "default_repo",
            "counted_once_since",
        ),
        "string",
    ),
    ("analytics", "labeller"): {**dict.fromkeys(("url", "model", "instructions"), "string"), "timeout": "number"},
}


class _Table(BaseModel):
    """A config table: a key it does not declare is refused, and a value of the wrong type is not coerced to it."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class CommitFile(_Table):
    """The `[runs.commit]` table."""

    model_config = ConfigDict(title="[runs.commit]")

    after: EnvName | None = Field(default=None, description="The merge commit the run applies.")
    before: EnvName | None = Field(default=None, description="The commit before it.")
    force: EnvName | None = Field(default=None, description="The parameter that marks a forced run.")
    task: EnvName | None = Field(
        default=None,
        description="The task a run is for.",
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
            "The run parameters that carry what a run applies. "
            "Each key names a parameter; a key left out is a parameter this instance has none of."
        ),
    )
    ssh_host: str = Field(
        default="",
        description="The machine whose timers the `systemd` adapter reads over SSH; unset reads this machine's.",
    )
    ssh_user: str = Field(default="", description="The user to sign in as over SSH.")
    ssh_port: int | None = Field(default=None, ge=1, le=65535, description="The machine's SSH port.")
    ssh_key: str = Field(
        default="",
        description="The file holding the SSH private key, never the key; a relative path is from beside this file.",
    )

    @model_validator(mode="after")  # noqa: V105 -- pydantic runs it
    def _reachable(self) -> RunsInstanceFile:
        given = [name for name in ("ssh_host", "ssh_user", "ssh_port", "ssh_key") if getattr(self, name)]
        if given and self.type != "systemd":
            raise ValueError(f"runs instance {self.name}: only the systemd adapter takes {given[0]}")
        if given and not self.ssh_host:
            raise ValueError(f"runs instance {self.name}: {given[0]} needs ssh_host")
        return self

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


class AccountFile(_Table):
    """One `[[accounts]]` table."""

    model_config = ConfigDict(title="[[accounts]]")

    harness: str = Field(
        description=f"The harness whose account this is, one of {', '.join(f'`{name}`' for name in ADAPTERS)}."
    )
    name: Text = Field(description="What a session's row records as its account.")
    env: dict[EnvName, str] = Field(
        default={},
        description=(
            "The environment variables a session's process takes to run on this account, such as the harness's "
            "configuration directory; never a secret, as they show in the process list."
        ),
    )
    adapter: Literal["herdr", "ssh"] | None = Field(
        default=None,
        description=(
            "The multiplexer adapter that reaches this account's machine: the built-in starter opens, watches and closes "
            "the account's sessions through it."
        ),
    )
    socket_path: str = Field(
        default="",
        description="herdr's socket, which the `herdr` adapter needs; a relative path is from beside this file.",
    )
    ssh_host: str = Field(default="", description="The machine to reach over SSH, which the `ssh` adapter needs.")
    ssh_user: str = Field(default="", description="The user to sign in as over SSH.")
    ssh_port: int | None = Field(default=None, ge=1, le=65535, description="The machine's SSH port.")
    ssh_key: str = Field(
        default="",
        description="The file holding the SSH private key, never the key; a relative path is from beside this file.",
    )
    usage_meter: str = Field(
        default="",
        description=(
            "The usage meter's name; accounts that are one login name the same one. An account's status line posts its "
            "usage to `POST /api/v1/accounts/{name}:reportUsage`, the JSON Claude Code hands it, whose `rate_limits` "
            "say each window's use and reset, and a reader of a harness's `pools` posts each pool's `usedPercentage` "
            "and `resetsOn` there too. An account at 99% of a window takes no session until it resets; with none posted "
            "it counts as one with room. A Cursor start reads the pool its model draws on (Account pick)."
        ),
    )
    session_limit: int | None = Field(
        default=None,
        ge=1,
        description="The most sessions this account runs at once. The board's session limit stays the total. The "
        "built-in starter counts each Ready or In Progress task whose live session records the account, places a start "
        "past the number on another account, and with none refuses it naming the full account, `fullAccounts` or not; "
        "the start is tried again. A session whose row names no account counts for the board alone.",
    )
    starpulse_url: str = Field(default="", description="StarPulse's address as this account's machine reaches it.")
    project_dir: str = Field(
        default="",
        description=(
            "Where the project is on this account's machine, an absolute path there: its sessions and `[workspace]` "
            "commands run in it. Unset, it is the settings file's project folder."
        ),
    )

    @field_validator("project_dir")  # noqa: V105 -- pydantic runs it
    @classmethod
    def _absolute(cls, project_dir: str) -> str:
        if project_dir and not PurePosixPath(project_dir).is_absolute():
            raise ValueError("project_dir must be an absolute path")
        return project_dir

    @field_validator("harness")
    @classmethod
    def _shipped(cls, harness: str) -> str:
        if harness not in ADAPTERS:
            raise ValueError(f"no harness adapter is named {harness!r}")
        return harness

    @model_validator(mode="after")  # noqa: V105 -- pydantic runs it
    def _addressed(self) -> AccountFile:
        needed = {"herdr": "socket_path", "ssh": "ssh_host"}.get(self.adapter or "")
        if needed and not getattr(self, needed):
            raise ValueError(f"the {self.adapter} adapter needs {needed}")
        return self


def _named_once(accounts: list[AccountFile]) -> list[AccountFile]:
    seen: set[tuple[str, str]] = set()
    for account in accounts:
        if (account.harness, account.name) in seen:
            raise ValueError(f"{account.harness} lists account {account.name!r} twice")
        seen.add((account.harness, account.name))
    return accounts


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
    topics: list[str] = Field(
        default_factory=list,
        description=(
            "Incident topics the session holding a task of this kind subscribes to, `incident.<topic>.>` for each, "
            "beside `incident.global.>` every holder has: `ci`. Each is a `[bridge.topics.<topic>]` table."
        ),
    )


class IncidentTopicFile(_Table):
    """The `[bridge.topics.<topic>]` table."""

    requires: list[RefKind] = Field(
        default_factory=list,
        description="Refuse an open whose `cites` names no ref of one of these kinds (`pipeline`).",
    )


class BridgeFile(_Table):
    """The `[bridge]` table."""

    model_config = ConfigDict(title="[bridge]")

    port: int = Field(default=4222, ge=1, le=65535, description="The port the server listens on, on localhost only.")
    store_dir: str | None = Field(
        default=None,
        description="Where JetStream keeps its streams. Default: `starpulse-nats` beside the config.",
    )
    sessions_dir: str | None = Field(
        default=None,
        description=(
            "Where `board_subscribe` and `sessions.inbox.register` record each session's inbox socket and token, and "
            "where `serve` reads them. Default: `starpulse-sessions` beside the config, which a CLI run from "
            "another checkout than the served one does not share; name a state path when they differ."
        ),
    )
    board: str = Field(
        default=DEFAULT_BOARD,
        pattern=r"^[A-Za-z0-9_-]+$",
        description="The `<board>` token of the subjects the bridge publishes, `starpulse.<board>.<entity>.<id>.<event>`.",
    )
    subscriptions: dict[str, SubscriptionRulesFile] = Field(
        default_factory=lambda: {"default": SubscriptionRulesFile(claim=["task.{task}.>"])},
        description=(
            "The subjects a session subscribes to, by the `kind` field of the task it holds, "
            "`[bridge.subscriptions.<kind>]`. A task whose kind has no table, or that names no kind, takes the `default` "
            "table's, or nothing without one; a session leaving the task drops the task's subjects. A file declaring no "
            'table has a `default` of `claim = ["task.{task}.>"]`; an empty `[bridge.subscriptions.default]` turns it off.'
        ),
    )

    topics: dict[str, IncidentTopicFile] = Field(
        default_factory=dict,
        description=(
            "The topics `board_incident` posts an incident to, `incident.<topic>.<key>`, each naming a shared thing "
            "tasks use, `[bridge.topics.<topic>]`: an open of an undeclared topic is refused. The board parks only the "
            "finder's task on the owner; a subscribed session judges its own hold. `global` (the board itself) is the "
            "one whose finder publishes straight to NATS and the one that pauses admission."
        ),
    )

    quiet_moves: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "The lane moves a session's consumer acks without notifying the session, by destination lane: "
            '`review = ["starpulse/task-actor"]` quiets the task actor\'s moves into Review. Each value names '
            "writers as the move's `actor` records them, or `self` for a move the receiving session wrote itself: the task actor's In Progress move "
            "for a recorded answer is written under the answering session, so a holder's own answer matches it. "
            "An answered move whose holder is told by the answer's own `holder_resume` line is marked quiet by the "
            "task actor, whatever this table says. "
            "A lane with no entry notifies every move, and the published subjects are unchanged."
        ),
    )

    quiet_checks: list[str] = Field(
        default_factory=list,
        description=(
            "The required checks a policy's command answers: a failing checks verdict whose every failed check is "
            "named here is acked without notifying the session, which the policy tells instead."
        ),
    )

    mcp_listen_port: int | None = Field(
        default=None,
        ge=1,
        le=65535,
        description=(
            "The loopback port of the `mcp-listen` child `serve` then supervises, which holds sessions' MCP "
            "`subscriptions/listen` streams across reloads and tells them of a changed tool set, so only a session "
            "with no open stream is restarted for one. A proxy in front of `serve` must send `/mcp` requests whose "
            "`Mcp-Method` header is `subscriptions/listen` to it. Unset starts none."
        ),
    )
    github_listen_port: int | None = Field(
        default=None,
        ge=1,
        le=65535,
        description=(
            "The port of the `github-listen` child `serve` then supervises while the `github` adapter is enabled, on that "
            "adapter's `host`: it verifies each delivery at `/ingest/github` and holds it in the `intake` stream while "
            "every worker is stopped for a migrate. A reload keeps it running until what it runs on changes. Point "
            "GitHub's webhook at this port. The child serves its own counts on its `/metrics`, not the Page API. "
            "Unset starts none."
        ),
    )
    remote_mcp_port: int | None = Field(
        default=None,
        ge=1,
        le=65535,
        description=(
            "The loopback port of the `remote-mcp` child `serve` then supervises, the MCP endpoint cloud sessions reach: "
            "every request carries the bearer token of `STARPULSE_REMOTE_MCP_TOKEN`, it serves the tools a session "
            "holding no task gets and its writes name the `claude-cloud` harness. With the variable unset it is not "
            "started. Unset starts none."
        ),
    )
    contexts_metrics_port: int | None = Field(
        default=None,
        ge=1,
        le=65535,
        description=(
            "The port the `contexts` child serves what it counts and the board's figures on, at `/metrics` on the intake "
            "receiver's host, else loopback. The `pulls` child serves what it counts on the intake receiver, and the "
            "Page API's `/metrics` holds neither's. Point Prometheus at all three. Unset, the `contexts` child serves "
            "no `/metrics`."
        ),
    )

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


class WorkspaceFile(_Table):
    """The `[workspace]` table."""

    model_config = ConfigDict(title="[workspace]")

    kind: WorkspaceKind = Field(
        default="none",
        description=(
            "The folder a task's sessions work in, made and removed by a policy's `make_workspace` and "
            "`remove_workspace`. `commands`: the owner's `make` and `remove` argvs, run in the project on the machine "
            "of the session's account through its adapter, and none on StarPulse's own; a "
            "session on a machine that lacks the recorded folder runs `make` there and the record names the new one. "
            "`remove` then runs for each folder made for the task, on each machine its sessions or `make` ran on that "
            "holds it; any failure, or an account `make` ran on that no adapter reaches now, keeps the record. "
            "`harness`: a session starts with its "
            "harness's own worktree option and `remove_workspace` asks the "
            "harness to remove it; the record names the project's folder. Claude Code removes only the worktree of a "
            "background session, as the `ssh` adapter starts one, and keeps one with uncommitted or unpushed work; "
            "any other worktree stays until a person removes it, and the action records why. Cursor Agent removes "
            "none. `none`: no record, and no git or checkout is needed. A `make` or `remove` command has 10 minutes: "
            "one still running then is recorded as failed and the workspace record stays as it was. What it started "
            "may run on, and on an account's machine so may the command."
        ),
    )
    make: list[str] = Field(
        default_factory=list,
        description=(
            "`commands` only, required: the argv that makes a task's folder, run with no shell in the project; `{id}` "
            "is the task's key and `{title}` its title. The last line it prints is the folder's absolute path. It can "
            "run again where the folder already exists, and then prints that folder."
        ),
    )
    remove: list[str] = Field(
        default_factory=list,
        description=(
            "`commands` only, required: the argv that removes a folder of an ended task; `{id}` is its key and "
            "`{folder}` a folder `make` printed."
        ),
    )

    @model_validator(mode="after")  # noqa: V105 -- pydantic runs it
    def _commands_named(self) -> Self:
        if self.kind == "commands" and not (self.make and self.remove):
            raise ValueError('kind = "commands" needs `make` and `remove`')
        return self


class SessionFile(_Table):
    """The `[session]` table."""

    model_config = ConfigDict(title="[session]")

    silence_s: float = Field(
        default=SessionLimits().silence_s,
        gt=0,
        description=(
            "Seconds a working task's session may send no OTel record before the task actor nudges it, unless a known "
            "wait holds the nudge off."
        ),
    )
    attach_s: float = Field(
        default=SessionLimits().attach_s,
        gt=0,
        description=(
            "Seconds a launched or resumed session has to report its start and still record why it was started; the task "
            "actor also waits this long before it tries a start it could not send again."
        ),
    )
    phase_s: float = Field(
        default=SessionLimits().phase_s,
        gt=0,
        description=(
            "Seconds a working task may stay in one phase with no phase-final event before it is parked in Needs "
            "attention, whatever its holder does; time it was frozen does not count."
        ),
    )
    phase_resumes: int = Field(
        default=SessionLimits().phase_resumes,
        ge=1,
        description="How often a holder is resumed in one phase with no phase-final event before its task is parked.",
    )
    fresh_after_s: float = Field(
        default=SessionLimits().fresh_after_s,
        ge=0,
        description=(
            "Seconds a task may be paused before its wake starts a new session, which reads the checkpoint the pause "
            "left, instead of reopening the earlier conversation. A pause that left none reopens it. 0, the default, "
            "always reopens."
        ),
    )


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


class SourceRuleFile(_Table):
    """One `[[store.source_rules]]` table."""

    model_config = ConfigDict(title="[[store.source_rules]]")

    match: str = Field(min_length=1, description="A regular expression that takes the whole of an older source.")
    producer: str = Field(pattern=PRODUCER_PATTERN, description="The producer the source is filed under.")
    key: str = Field(
        default="",
        description=(
            "The source's key, as a replacement template of `match`: `\\1` is its first group. Left out, or expanding "
            "to nothing, it is `default`. It is lower-cased, and a key that still holds a character none may becomes "
            "`sha256-` and the first 24 hex digits of the SHA-256 of the expanded text."
        ),
    )


def _expands(rule: SourceRuleFile) -> SourceRuleFile:
    try:
        re.compile(rule.match).sub(rule.key, "")
    except (re.error, IndexError) as error:
        raise ValueError(f"match {rule.match!r} with key {rule.key!r}: {error}") from None
    return rule


class StoreFile(_Table):
    """The `[store]` table."""

    model_config = ConfigDict(title="[store]")

    source_rules: list[Annotated[SourceRuleFile, AfterValidator(_expands)]] = Field(
        default=[],
        description=(
            "How `starpulse migrate` reads a task source an older release stored as free text, once, as it upgrades "
            "the store: the first rule whose `match` takes the whole source gives its producer and key. A source no "
            "rule takes is kept when it already reads `producer:key` (an incident's `incident.<topic>.<key>` becomes "
            "`incident:<topic>.<key>`), and any other moves to the end of its task's description as a `Provenance:` "
            "line."
        ),
    )


def _topics_agree(bridge: BridgeFile) -> None:
    if unmatchable := [topic for topic in bridge.topics if topic != token(topic)]:
        raise ValueError(
            f"topics {unmatchable} are not subject tokens, so the CLI's normalized topic never matches them"
        )
    for kind, rules in bridge.subscriptions.items():
        if undeclared := sorted(set(rules.topics) - set(bridge.topics)):
            raise ValueError(f"subscriptions.{kind}.topics {undeclared} name no [bridge.topics.<topic>] table")


def _known_zone(board: dict[str, Any]) -> dict[str, Any]:
    name = board.get("timezone", "UTC")
    try:
        ZoneInfo(name)
        if name in ("localtime", "posixrules", "Factory"):  # zones of this host that no browser reads
            raise ValueError(name)
    except ZoneInfoNotFoundError, TypeError, ValueError:
        raise ValueError("timezone must be an IANA zone name such as Europe/Berlin") from None
    return board


class ConfigFile(_Table):
    """The whole `starpulse.toml`."""

    model_config = ConfigDict(title="Top level")

    database_url: str | None = Field(
        default=None,
        description=(
            "The `sqlite:///` URL of the history store's file; unset, `starpulse-history.sqlite` beside the config. "
            "SQLite is the only store StarPulse supports."
        ),
    )
    store: StoreFile | None = Field(
        default=None, description="What upgrading the history store reads of the data it holds."
    )
    worker_memory: dict[Literal["writer", "api", "contexts"], MemoryFile] = Field(
        default={},
        description=(
            "The memory limits (proportional size on Linux, resident size on macOS) `serve` holds its "
            "children to, in megabytes (see Child processes), set as `[worker_memory.writer]`, `[worker_memory.api]` and "
            "`[worker_memory.contexts]` with either key left out. "
            "Past `soft_mb` it replaces the child, past `hard_mb` it kills and restarts it. Defaults, soft/hard: "
            + ", ".join(f"`{context}` {soft}/{hard}" for context, (soft, hard) in WORKER_MEMORY_MB.items())
            + "."
        ),
    )

    @field_validator("database_url")
    @classmethod
    def _sqlite_file(cls, url: str | None) -> str | None:
        if url is not None:
            sqlite_file(url)
        return url

    @field_validator("worker_memory", mode="before")
    @classmethod
    def _no_retired_child(cls, memory: Any) -> Any:
        if isinstance(memory, dict) and (retired := sorted(memory.keys() & _RETIRED_MEMORY)):
            raise ValueError(
                f"{retired[0]} no longer has a process of its own; set [worker_memory.contexts], the limit of the one "
                "process that runs every background context"
            )
        return memory

    host: str = Field(
        default="127.0.0.1",
        min_length=1,
        description=(
            "The address `serve` and `api` listen on; the default answers this machine only, and `0.0.0.0` "
            "answers the network. The `--host` flag overrides it."
        ),
    )
    port: int = Field(
        default=8766,
        ge=1,
        le=65535,
        description=(
            "The port `serve` listens on. The `--port` flag overrides it. The intake receiver or the `[bridge]` "
            "listener on the same host and port is refused at load."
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
    faro_url: Text | None = Field(
        default=None,
        description=(
            "The Grafana Faro collector the page sends its web vitals and its own timings to: an absolute URL, or a path "
            "on the page's own origin that a proxy forwards. Unset: the page sends nothing."
        ),
    )
    task_search_url: Text | None = Field(
        default=None,
        description=(
            "The task search the `board_search` tool asks (`POST <url>/tasks/search`); unset: the tool is not listed."
        ),
    )
    start_sessions: bool = Field(
        default=True,
        description=(
            "false: this server starts and resumes no session. Set it on a copy of another server's store, whose held tasks it would otherwise resume."
        ),
    )
    start_stored_adapters: bool = Field(
        default=True,
        description=(
            "false: `serve` starts none of the stored adapters, the ones the Admin API enables in the store, and binds "
            "none of their ports; their rows stay as they are. Set it on a copy of another server's store, which would "
            "otherwise take that server's ports and telemetry. Restart `serve` after changing it."
        ),
    )
    overlapping_rules: Literal["refuse", "report"] = Field(
        default="refuse",
        description=(
            "What a policy or board machine save does with two rules that could move one task at once. `refuse`: the save "
            "is refused, naming each pair. `report`: it is stored and the server logs each pair. Restart `serve` after "
            "changing it."
        ),
    )
    alert_owner_prefix: Text | None = Field(
        default=None,
        description=(
            "The label prefix marking a task as the owner of the alert the rest of the label names, such as "
            "`alert-owner-`; the task actor then starts a Ready one itself, past the session cap. Unset: it does not."
        ),
    )
    harness: str = Field(
        default=DEFAULT_HARNESS,
        description="The harness adapter a session runs in: its running sessions and inbox sockets are reached through it. "
        f"{', '.join(f'`{name}`' for name in ADAPTERS)} ship.",
    )
    harnesses_file: str | None = Field(
        default=None,
        description="A file, relative to this one, that declares the tiers, per-harness models and each harness's "
        "`usage_period`.",
    )
    validation_profile_file: str | None = Field(
        default=None,
        description="A JSON file, relative to this one, of the rules for a task's fields (Validation profile). `serve` "
        "reads it at each start and reload; a refused file leaves the applied rules in force.",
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
    webhook_token_env: EnvName | None = Field(
        default=None,
        description=(
            "The environment variable holding the bearer token `POST /intake/grafana` requires; the value is the name, "
            "never the token. With the `grafana` adapter on, each notice is saved as one `NOTICE_RECEIVED` event of the "
            "`alert-notice` machine, answered 202 with no command run; 503 when the log took nothing, so the sender "
            "retries. 404 when this is unset or the adapter is off."
        ),
    )
    github_token_env: EnvName | None = Field(
        default=None,
        description=(
            "The name of an environment variable holding a GitHub token. `serve` exports its value as `GITHUB_TOKEN` "
            "and `GH_TOKEN` before it starts any worker, so the GitHub reads and the child processes sign in with it; unset, "
            "or naming an unset variable, leaves both as they were. The value is the name, never the token."
        ),
    )
    runs: list[RunsInstanceFile] = Field(default=[], description="One instance of a runs adapter per `[[runs]]` table.")
    accounts: Annotated[list[AccountFile], AfterValidator(_named_once)] = Field(
        default=[],
        description=(
            "Each harness's accounts. The built-in starter takes one by the stored [account pick](#account-pick), and "
            "the session records it. A harness none of whose accounts names an `adapter` starts no session. An account is down when a call on its "
            "route fails and the route then does not answer: the log holds the whole error once, "
            "`GET /api/v1/accounts` a short reason, and the built-in starter places no session on it, until a call on "
            "the route is good again or `POST /api/v1/accounts/{name}:reconnect` finds it back. Nothing retries it on "
            "a timer. For an account that names an `adapter`, StarPulse reads when a session ended or last wrote, and which "
            "account a conversation belongs to, on that account's machine through the adapter, from its "
            "`CLAUDE_CONFIG_DIR`, so those folders need not be on StarPulse's machine."
        ),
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
    board: Annotated[dict[str, Any], AfterValidator(_known_zone)] = Field(
        default={},
        description=(
            "The native board's settings, shown in the Board examples above. With no `[board]` table the view draws "
            "its own Markdown board."
        ),
    )
    scheduler: dict[str, Any] | None = Field(
        default=None, description="The scheduler's policy; every key is optional (see Scheduler)."
    )
    analytics: dict[str, Any] | None = Field(
        default=None,
        description="What harness telemetry is read against (see docs/sources.md).",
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
            "The name of the alert that fires while no Claude Code account has room to start a session. While a pick would "
            "open on Claude Code (the selected harness, unless new work leaves it: Dispatch, below), the scheduler starts "
            "nothing while that alert's latest event is `firing`, and it wakes on `resolved`; the task actor keeps a "
            "resume or restart that opens on Claude Code waiting the same way; `fullAccounts` lifts both; unset, nothing "
            "waits for room."
        ),
    )
    board_fault_deploy: str | None = Field(
        default=None,
        description=(
            "The deploy component whose `applied` event releases a task whose session start failed on a board fault "
            "(the start failed in StarPulse, not for the task): the task actor parks it in "
            "Waiting on `starpulse.<board>.deploy.<component>.applied`; unset, it keeps the failure as a failed run, which "
            "a policy's rule reacts to."
        ),
    )
    session: SessionFile = Field(
        default_factory=SessionFile,
        description="The times and counts the task actor holds a session to (see Task actor).",
    )
    workspace: WorkspaceFile = Field(
        default_factory=WorkspaceFile,
        description="The workspace a task gets: the folder its sessions work in (see [workspace]).",
    )
    bridge: BridgeFile = Field(
        default_factory=BridgeFile,
        description="The NATS server `serve` supervises, which it requires (see The NATS server).",
    )

    @field_validator("board")
    @classmethod
    def _actor_takes_only_repo(cls, board: dict[str, Any]) -> dict[str, Any]:
        actor = board.get("actor")
        if "actor" in board and not isinstance(actor, dict):
            raise ValueError("actor must be a [board.actor] table")
        if actor:
            unknown = sorted(actor.keys() - {"owner_source", "repo", "merge_label"})
            if unknown:
                raise ValueError(
                    f"the [board.actor] table takes only owner_source, repo and merge_label, not {', '.join(unknown)}"
                )
            for key in ("owner_source", "repo", "merge_label"):
                if not isinstance(actor.get(key, ""), str):
                    raise ValueError(f"{key} must be text")
        if not isinstance(board.get("alert_rules", ""), str):
            raise ValueError("alert_rules must be text")
        if not isinstance(board.get("one_spec_per_milestone", True), bool):
            raise ValueError("one_spec_per_milestone must be true or false")
        return board

    @model_validator(mode="after")
    def _tables_agree(self) -> ConfigFile:
        _topics_agree(self.bridge)
        if dup := _repeated([run.name for run in self.runs]):
            raise ValueError(f"runs instance {dup} is configured twice")
        if dup := _repeated([repo.name for repo in self.repos]):
            raise ValueError(f"repos entry {dup} is configured twice")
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
