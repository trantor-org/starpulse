"""The collaborators a deployment may leave unconfigured, which the request handler's routes read from one place."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from starpulse.sessions.harness import DEFAULT as DEFAULT_HARNESS

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.board.adapters.display_settings import DisplaySettings
    from starpulse.contracts.analytics import Analytics
    from starpulse.event_log.machine_store import MachineStore
    from starpulse.event_log.store.policy_registry import PolicyRegistry
    from starpulse.harness.adapters.outbound.harness_settings import HarnessSettings
    from starpulse.harness.model.harnesses import Harnesses
    from starpulse.intake.configured import Adapters
    from starpulse.pulls.adapters.outbound.pulls import PullStore
    from starpulse.runs.adapters.inbound.cloudevents import CloudEventsIngest
    from starpulse.scheduler.adapters.remote import Remote
    from starpulse.scheduler.adapters.runtime import Runtime
    from starpulse.sessions.ports.harness import SessionRestarts
    from starpulse.views.ports.signal_folds import SignalFoldReader


@dataclass(frozen=True)
class Services:
    """What the routes use beside the Board: each field None (or empty) leaves its routes unconfigured."""

    harnesses: Harnesses | None = None
    harness_settings: HarnessSettings | None = None
    """The harness config `PUT /api/harnesses` keeps over `harnesses`; None refuses the PUT."""
    harness: str = DEFAULT_HARNESS
    """The board's one harness (doc-2511 D9), named on each session a task answers: a pin records no harness of its own."""
    sessions: Callable[[str | None], list[dict[str, Any]]] | None = None
    """Every harness's sessions bound to the task named, or to any open one, each with its state."""
    ask_start: Callable[..., None] | None = None
    """Hands the task actor a task's session start in the harness the page picked; the actor launches it."""
    dispatch: Callable[[str, str, str, bool], bool] | None = None
    """Publishes the dispatch of a session to a task, with the holder it replaces: `(task, session, replaces, rebind)`."""
    tell_holder: Callable[[str, str], None] | None = None
    """Wakes the session holding a task with a reason: `(task, reason)`; None tells nobody."""
    open_incident: Callable[[str, dict[str, Any]], None] | None = None
    """Asks the task actor to open the incident a source names, with its `type`, `key`, `owner`, `finder` and
    `failingPull`; None refuses `PUT /api/incidents`."""
    incident_requires: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """The ref kinds an open of each incident type must cite; `PUT /api/incidents` refuses one citing none of a kind."""
    entrypoint: Callable[[str], str] | None = None
    """The `claude_code.entrypoint` of a session's running process, empty when none runs: a project thread's is `sdk-cli`."""
    live: Callable[[str], bool] | None = None
    """Whether the harness confirms the session an id names is running: a dispatch of any other id is refused."""
    events: CloudEventsIngest | None = None
    restarts: SessionRestarts | None = None
    """Stops and resumes a held session for `POST /api/tasks/{id}/restart`, and says whether one is idle for the v1 route;
    None starts and resumes none."""
    ask_restart: Callable[[str, str], bool] | None = None
    """Hands the task actor the restart of `(holder, task)`; False when one of that session is already asked."""
    restart_asked: Callable[[str], str | None] | None = None
    """The task the unended restart of a holder was asked on, None for none."""
    restart_checkpoint: Callable[[str, str | None], None] | None = None
    """Keeps `(task, checkpoint)` as the restart under way on the task, or with None withdraws it, for the task actor."""
    webhook: Callable[[str | None, bytes], tuple[int, dict]] | None = None
    """Answers one `POST /intake/grafana`: `(authorization, body)` to `(status, JSON body)`."""
    scheduler: Runtime | Remote | None = None
    display: DisplaySettings | None = None
    """The display and theme choices Admin keeps for every device."""
    faro_url: str | None = None
    """The collector the served page is told to send its web vitals and timings to; None tells it none."""
    contract: Callable[[], dict[str, Any]] | None = None
    ready: Callable[[], dict[str, Any]] | None = None
    pulls: PullStore | None = None
    telemetry: SignalFoldReader | None = None
    analytics: Analytics | None = None
    #: Each declared machine document by name (the board's, the project's and the built-in ones), which the store's
    #: active definitions overlay.
    documents: Callable[[], dict[str, Mapping[str, Any]]] | None = None
    #: The machines the store holds, which the machine write routes change; None refuses them.
    machines: MachineStore | None = None
    #: The forge adapter's described machines, which a policy may bind beside the declared ones.
    forge_machines: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    #: The named policies the policy routes read and write; None refuses them.
    policy_registry: PolicyRegistry | None = None
    #: The adapters the Admin API configures; None refuses the adapter routes.
    adapters: Adapters | None = None
    #: Seconds a rendered `/metrics` page is served again; 0 renders each scrape.
    scrape_cache_s: float = 0.0
    #: The series every `serve` process counts with prometheus_client, from its multiprocess files.
    worker_metrics: Callable[[], str] | None = None
    alert_owner_metrics: Callable[[], str] | None = None
    flow_aggregate_metrics: Callable[[], str] | None = None
    autopilot_metrics: Callable[[], str] | None = None
    storage_metrics: Callable[[], str] | None = None
    bridge_metrics: Callable[[], str] | None = None
    #: Whether the app builds its OpenAPI document before it accepts; False leaves it to the first request for it.
    prerenders_document: bool = True
    follower_lag_metrics: Callable[[], str] | None = None
    board_flow_metrics: Callable[[], str] | None = None
    slice_outlier_metrics: Callable[[], str] | None = None
    child_cpu_metrics: Callable[[], str] | None = None
    outbox_metrics: Callable[[], str] | None = None
    intake_metrics: Callable[[], str] | None = None

    def harness_config(self) -> Harnesses | None:
        """The harness config `GET /api/harnesses` answers and `/start` checks: the kept one, else the declared one."""
        return self.harness_settings.read() if self.harness_settings else self.harnesses
