"""The scheduler's selected harness: the one it starts and whose session cap and credit pause apply."""

import logging
from collections.abc import Callable

from starpulse.contracts.harness import Harness
from starpulse.event_log.event_log import EventLog

logger = logging.getLogger(__name__)

KEY = "scheduler.harness"
DEFAULT = Harness.CLAUDE_CODE


class HarnessSetting:
    """The harness name in the store; missing or unreadable rows read as `claude-code`."""

    def __init__(self, log: EventLog, can_start: Callable[[str], bool] = lambda _: True) -> None:
        self.log = log
        self.can_start = can_start

    def get(self) -> str:
        try:
            raw = self.log.setting(KEY)
        except Exception as exc:
            logger.warning("StarPulse scheduler: reading the harness failed: %s", exc)
            return DEFAULT
        try:
            return Harness(raw)
        except ValueError:
            return DEFAULT

    def set(self, value: object) -> None:
        """Keep a harness name that can start sessions; anything else raises ValueError."""
        try:
            name = Harness(value).value
        except ValueError:
            raise ValueError(f"harness must be one of {', '.join(Harness)}") from None
        if not self.can_start(name):
            raise ValueError(f"harness must be one that can start sessions, not {name!r}")
        self.log.set_setting(KEY, name)
