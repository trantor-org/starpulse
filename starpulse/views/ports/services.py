"""The collaborators a deployment may leave unconfigured, which the request handler's routes read from one place."""

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple

from starpulse.contracts.sessions.signals import Signal
from starpulse.sessions.harness import DEFAULT as DEFAULT_HARNESS

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.event_log.asks.start_requests import Profile
    from starpulse.event_log.machines.machine_store import MachineStore
    from starpulse.event_log.sessions.helpers import Helpers
    from starpulse.event_log.sessions.tool_calls import ToolCalls
    from starpulse.event_log.state.display_settings import DisplaySettings
    from starpulse.event_log.store.policy_registry import PolicyRegistry
    from starpulse.harness.model.analytics import Analytics
    from starpulse.harness.model.harnesses import Harnesses
    from starpulse.harness.ports.kept_harnesses import KeptHarnesses
    from starpulse.intake.declaration.configured import Adapters
    from starpulse.pulls.ports.stored_pulls import CitedPulls
    from starpulse.runs.ports.jobs import StoredJobs
    from starpulse.scheduler.ports.controls import SchedulerControls
    from starpulse.sessions.ports.accounts import AccountDirectory
    from starpulse.sessions.ports.harness import Detected, SessionRestarts
    from starpulse.sessions.ports.notify import Registration
    from starpulse.views.ports.signal_folds import SignalFoldReader


class Collected(NamedTuple):
    """The messages waiting for a session, oldest first, each `{id, text, sentOn}`, and the call that marks them delivered."""

    messages: list[dict[str, Any]]
    delivered: Callable[[], None]


@dataclass(frozen=True)
class Services:
    """What the routes use beside the Board: each field None (or empty) leaves its routes unconfigured."""

    harnesses: Harnesses | None = None
    harness_settings: KeptHarnesses | None = None
    """The harness config `PATCH /api/v1/harnesses` keeps over `harnesses`; None refuses the PATCH."""
    accounts: AccountDirectory | None = None
    """The accounts `GET /api/v1/accounts` answers, `:reconnect` tries and `:reportUsage` takes usage for."""
    harness: str = DEFAULT_HARNESS
    """The board's one harness (doc-2511 D9), named on each session a task answers: a pin records no harness of its own."""
    sessions: Callable[..., list[dict[str, Any]]] | None = None
    """Every harness's sessions bound to the task named, or to any open one, each with its state; with `ids` (row UUIDs)
    or `sessions` (the ids a harness calls them), only those (`SessionStates.rows`)."""
    keep_usage: Callable[[str, Mapping[str, Mapping[str, float]]], None] | None = None
    """Keeps the windows posted for a usage meter; raises `Unavailable` as `report_session` does."""
    report_session: Callable[[str, str, datetime, bool], None] | None = None
    """Publishes what a session says of itself: `(session, event, at, blocked)`; raises `Unavailable` while the stream does not answer."""
    note_activity: Callable[[str, Iterable[Signal]], None] | None = None
    """Notes what a task's session did, for a harness that exports no record; raises `Unavailable` as `report_session` does."""
    note_prompt: Callable[[str, str, float], None] | None = None
    """Notes a prompt `(session, prompt, at)` a session's hook reports, for a harness whose transcript names no typist."""
    record_spend: Callable[..., None] | None = None
    """Adds a Cursor turn's tokens to its task, once per `generation_id`, and keeps the turn's start and end."""
    keep_turn_start: Callable[[str], None] | None = None
    """Keeps when a Cursor turn started, by `generation_id`, for the spend record its `stop` writes."""
    helpers: Helpers | None = None
    """The background helpers of each session, for a harness whose turn end names none."""
    tool_calls: ToolCalls | None = None
    """The finished tool calls of each session, for a harness asked for a line of text every so many."""
    collect_messages: Callable[[str], Collected] | None = None
    """The messages waiting for a session; raises `Unavailable` as `report_session` does."""
    turn_messages: Callable[[str], tuple[str, Callable[[], None]]] | None = None
    """The one text of what waits for a session in its turn, empty for nothing, and the call that marks it delivered."""
    register_inbox: Callable[[Registration], None] | None = None
    """Keeps the inbox a session's hook posted."""
    ask_start: Callable[..., None] | None = None
    """Hands the task actor a task's session start in the harness the page picked; the actor launches it."""
    #: Whether a start of `(task, harness)` moves the task off its running session: None when it moves nothing, else why
    #: it cannot, "" when it can.
    harness_move: Callable[[str, str], str | None] | None = None
    ask_link: Callable[[Mapping[str, Any], str], tuple[str, dict[str, Any]] | None] | None = None
    """Hands the task actor a pull request link ask `(data, type)` and returns its answer, None when none comes in time;
    None with no task actor."""
    cite: Callable[[str, str, Sequence[str]], None] | None = None
    """Links the task `(key, uuid)` to each pull request reference a `REFERENCE` document of it names."""
    #: Asks the task actor to hold a task for a session that takes it, and returns its answer.
    ask_take: Callable[[Mapping[str, Any]], tuple[str, dict[str, Any]] | None] | None = None
    #: Asks the task actor to move a held task's session to another account, and returns its answer.
    ask_switch: Callable[[Mapping[str, Any]], tuple[str, dict[str, Any]] | None] | None = None
    #: The mark of a session a task was switched away from; None for any other session.
    switched: Callable[[str], Mapping[str, Any] | None] = lambda session: None
    #: Appends the (machine, event, task) a `finishPhase` call ends a phase with; None: the server takes none.
    record_phase: Callable[[str, str, str], object] | None = None
    #: Appends the (machine, event, actor, task, run, at, event id) of a `:transition` outside the Board; None: the server
    #: takes none.
    record_move: Callable[[str, str, str, str | None, str | None, float, str], object] | None = None
    dispatch: Callable[[str, str, str, bool], bool] | None = None
    """Publishes the dispatch of a session to a task, with the holder it replaces: `(task, session, replaces, rebind)`."""
    tell_holder: Callable[[str, str], None] | None = None
    """Wakes the session holding a task with a reason: `(task, reason)`; None tells nobody."""
    open_incident: Callable[[str, dict[str, Any]], None] | None = None
    """Asks the task actor to open the incident a source names, with its `type`, `key`, `owner`, `finder` and
    `failingPull`; None refuses `POST /api/v1/incidents`."""
    incident_requires: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """The ref kinds an open of each incident type must cite; `POST /api/v1/incidents` refuses one citing none of a kind."""
    entrypoint: Callable[[str], str] | None = None
    """How a session was opened, by what its hooks registered, empty when they did not say: a project thread's is `sdk-cli`."""
    live: Callable[[str], bool] | None = None
    """Whether the harness confirms the session an id names is running: a dispatch of any other id is refused."""
    running: Callable[[], Collection[str]] | None = None
    """Every id the sessions the harness confirms running go by; None where no harness says."""
    temporal_completion: (
        Callable[[str | None, Mapping[str, str], Mapping[str, str]], tuple[int, dict[str, Any]]] | None
    ) = None
    """Answers one `POST /intake/temporal-completion`: `(authorization, headers, query)` to `(status, JSON body)`."""
    jobs: StoredJobs | None = None
    restarts: SessionRestarts | None = None
    """Says whether a held session is running, for `POST /api/v1/tasks/{id}:restart`; None restarts none."""
    ask_restart: Callable[[str, str], bool] | None = None
    """Hands the task actor the restart of `(holder, task)`; False when one of that session is already asked."""
    restart_asked: Callable[[str], str | None] | None = None
    """The task the unended restart of a holder was asked on, None for none."""
    ask_profile: Callable[[str, Profile | None], None] | None = None
    """Keeps the change of pair a task's holding session is to be restarted on, or with None drops it."""
    webhook: Callable[[str | None, bytes], tuple[int, dict]] | None = None
    """Answers one `POST /intake/grafana`: `(authorization, body)` to `(status, JSON body)`."""
    scheduler: SchedulerControls | None = None
    display: DisplaySettings | None = None
    """The display and theme choices Admin keeps for every device."""
    faro_url: str | None = None
    """The collector the served page is told to send its web vitals and timings to; None tells it none."""
    contract: Callable[[], dict[str, Any]] | None = None
    ready: Callable[[], dict[str, Any]] | None = None
    pulls: CitedPulls | None = None
    telemetry: SignalFoldReader | None = None
    analytics: Analytics | None = None
    #: Each declared machine document by name (the board's, the project's and the built-in ones), which the store's
    #: active definitions overlay.
    documents: Callable[[], dict[str, Mapping[str, Any]]] | None = None
    #: The machines the store holds, which the machine write routes change; None refuses them.
    machines: MachineStore | None = None
    #: The described machines StarPulse ships, the forge adapter's and the milestone's, which a policy may bind beside the
    #: declared ones.
    shipped_machines: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    #: The named policies the policy routes read and write; None refuses them.
    policy_registry: PolicyRegistry | None = None
    #: Whether a save logs two rules that could move one task at once, rather than refusing them.
    report_overlaps: bool = False
    #: The adapters the Admin API configures; None refuses the adapter routes.
    adapters: Adapters | None = None
    #: Seconds a rendered `/metrics` page is served again; 0 renders each scrape.
    scrape_cache_s: float = 0.0
    #: Whether the app builds its OpenAPI document before it accepts; False leaves it to the first request for it.
    prerenders_document: bool = True

    #: The names of the configured accounts, one of which a manual account pick names.
    account_names: frozenset[str] = frozenset()
    #: The models of the harness named, as its program last listed them, or None for a harness it has none of; with no
    #: callable, the server detects none.
    detected_models: Callable[[str], Detected | None] | None = None

    def harness_config(self) -> Harnesses | None:
        """The harness config `GET /api/v1/harnesses` answers and `:start` checks: the kept one, else the declared one."""
        return self.harness_settings.read() if self.harness_settings else self.harnesses

    def harness_ids(self) -> Mapping[str, str]:
        """The id of each harness's row, by its name; none where the server keeps no harness config."""
        return self.harness_settings.ids() if self.harness_settings else {}
