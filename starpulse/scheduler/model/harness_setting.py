"""The scheduler's selected harness: the one it starts and whose session cap and credit pause apply."""

import logging
from collections.abc import Callable
from typing import Any

from starpulse.contracts.harness import Harness
from starpulse.event_log.event_log import EventLog

logger = logging.getLogger(__name__)

DEFAULT = Harness.CLAUDE_CODE


class HarnessSetting:
    """The harness name in the store; missing or unreadable rows read as `claude-code`."""

    def __init__(
        self, log: EventLog, can_start: Callable[[str], bool] = lambda _: True, declared: dict[str, Any] | None = None
    ) -> None:
        """`can_start` judges a harness where this process writes the store itself; `declared`, the config the file holds
        in its own shape, has the writer judge it the same way. Without them any harness stands."""
        self.log = log
        self.can_start, self.declared = can_start, declared

    def get(self) -> str:
        try:
            return self.log.scheduler_settings().harness
        except Exception as exc:
            logger.warning("StarPulse scheduler: reading the harness failed: %s", exc)
            return DEFAULT

    def set(self, value: object) -> None:
        """Keep a harness name that can start sessions; anything else raises ValueError."""

        def columns() -> dict[str, Harness]:
            try:
                name = Harness(value)
            except ValueError:
                raise ValueError(f"harness must be one of {', '.join(Harness)}") from None
            if not self.can_start(name.value):
                raise ValueError(f"harness must be one that can start sessions, not {name.value!r}")
            return {"harness": name}

        self.log.set_harness(value, self.declared, columns)
