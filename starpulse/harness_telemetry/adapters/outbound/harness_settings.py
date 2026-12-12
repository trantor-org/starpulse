"""The harness config `PUT /api/harnesses` keeps in `harness_config`, over the one the config file declares."""

import logging
from typing import TYPE_CHECKING

from starpulse.contracts.settings import HarnessConfig
from starpulse.harness_telemetry.model.harnesses import HarnessError, Harnesses, parse_harnesses

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.event_log import EventLog

logger = logging.getLogger(__name__)


class HarnessSettings:
    """The kept harness config, or the declared one while none is kept or the kept one no longer parses."""

    def __init__(self, log: EventLog, declared: Harnesses) -> None:
        self._log = log
        self.declared = declared

    def read(self) -> Harnesses:
        try:
            return self.current()
        except Exception as exc:  # fail closed: a reader sees the declared config while the store is unreadable
            logger.warning("harness settings: reading the kept config failed: %s", exc)
            return self.declared

    def can_start(self, name: str) -> bool:
        """Whether the kept config says a session can start on the harness `name`."""
        return self.read().can_start(name)

    def current(self) -> Harnesses:
        """The kept config, or the declared one while none is kept; raises when the store cannot be read, so a write
        never builds on the declared config over a kept one it failed to read."""
        kept = self._log.harness_config()
        if not kept:
            return self.declared
        raw = {
            "tiers": list(kept[0].tiers),
            "harnesses": {
                row.harness.value: {
                    "label": row.label,
                    "sessions": row.sessions,
                    "reason": row.reason,
                    "tiers": {name: tier.model_dump(exclude_none=True) for name, tier in row.tiers.items()},
                }
                for row in kept
            },
        }
        try:
            return parse_harnesses(raw)
        except HarnessError as exc:
            logger.warning("harness settings: the kept config is invalid: %s", exc)
            return self.declared

    def write(self, harnesses: Harnesses) -> None:
        body = harnesses.as_toml()["harnesses"]
        self._log.put_harness_config(
            [HarnessConfig.model_validate({"harness": name, **spec}) for name, spec in body.items()]
        )
