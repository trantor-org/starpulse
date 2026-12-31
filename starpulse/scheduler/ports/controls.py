"""The scheduler's settings and status, as the worker's own runtime and another process's stand-in both offer them."""

from collections.abc import Mapping
from typing import Any, Protocol

from starpulse.contracts.sessions.account_pick import AccountRule, OutOfUsage
from starpulse.scheduler.model.account_pick import AccountPickSetting


class SchedulerControls(Protocol):
    """Each setter keeps its value and wakes the scheduler; a value its setting refuses raises `ValueError`."""

    account_pick: AccountPickSetting

    def set_enabled(self, value: bool) -> None: ...

    def set_window(self, raw: object) -> None: ...

    def set_harness(self, raw: object) -> None: ...

    def set_session_cap(self, raw: object) -> None: ...

    def set_account_pick(
        self,
        rule: AccountRule | None = None,
        high_water_percent: int | None = None,
        target: str | None = None,
        out_of_usage: OutOfUsage | None = None,
    ) -> None: ...

    def set_full_accounts(self, value: bool) -> None: ...

    def set_limits(self, changes: Mapping[str, object]) -> None: ...

    def settings(self) -> dict[str, Any]: ...

    def served_status(self) -> dict[str, Any]: ...
