"""The config section the views worker reads, in a leaf module so `runtime` names it without importing the worker."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ipaddress import IPv4Network, IPv6Network
    from pathlib import Path

    from starpulse.harness.model.analytics import Analytics
    from starpulse.harness.model.harnesses import Harnesses
    from starpulse.pulls.model.pins import Repo
    from starpulse.runs.model.config import Producer
    from starpulse.scheduler.model.config import Scheduler
    from starpulse.sessions.ports.harness import Account, SessionHarness


class BridgeAddress(Protocol):
    """Where the page asks the bridge for its metrics and finds the session inboxes, and what an incident open must cite."""

    @property
    def enabled(self) -> bool: ...
    @property
    def port(self) -> int: ...
    @property
    def board(self) -> str: ...
    @property
    def incident_requires(self) -> Mapping[str, tuple[str, ...]]: ...
    @property
    def sessions_dir(self) -> str | None: ...
    @property
    def mcp_listen_port(self) -> int | None: ...


class ApiConfig(Protocol):
    """The config section the page reads; `runtime` loads the root config and hands it in, as no context imports it."""

    database_url: str | None
    board: Mapping[str, object]
    read_model: bool
    analytics: Analytics
    harnesses: Harnesses | None
    producers: tuple[Producer, ...]
    repos: tuple[Repo, ...]
    scheduler: Scheduler
    bridge: BridgeAddress
    start_sessions: bool
    harness: str
    accounts: tuple[Account, ...]
    task_actor: bool
    webhook_producer: str | None
    webhook_token_env: str | None
    tls: tuple[Path, Path] | None
    writers: tuple[IPv4Network | IPv6Network, ...]
    alert_owner_prefix: str | None
    faro_url: str | None
    links: tuple[Mapping[str, str], ...]
    task_search_url: str | None
    overlapping_rules: str

    @property
    def contexts_metrics_address(self) -> tuple[str, int] | None: ...

    def session_harness(self) -> SessionHarness: ...

    def session_harnesses(self) -> Mapping[str, SessionHarness]: ...
