"""The cpu and memory limits an operator sets from StarPulse Admin: kept in the history store, they override the
`[scheduler.limits]` in `starpulse.toml` until cleared, in `scheduler_settings`. The sampler reads them on every reading, so a change needs no
restart."""

import json
import logging
from collections.abc import Mapping

import _starpulse_scheduler

from starpulse.contracts.values.store_values import Dimension
from starpulse.event_log.log.event_log import EventLog

logger = logging.getLogger(__name__)

NAMES = (Dimension.CPU, Dimension.MEMORY)


class CapacityLimitSetting:
    """Each of cpu and memory's limit in the store, or none: a dimension with none, or one that cannot be read, keeps the
    config limit."""

    def __init__(self, log: EventLog) -> None:
        self.log = log

    def get(self, name: str) -> float | None:
        if name not in NAMES:  # the loop asks of every capacity dimension, and only cpu and memory have a limit to set
            return None
        try:
            return getattr(self.log.scheduler_settings(), f"{name}_limit")
        except Exception as exc:  # an unreadable limit is none; the config limit still holds
            logger.warning("StarPulse scheduler: reading the %s limit failed: %s", name, exc)
            return None

    def set(self, changes: Mapping[str, object]) -> None:
        """Keep each `changes` value as that dimension's limit, or with None clear it; a dimension left out stays. A name
        but cpu or memory, or a value but a number above zero and at most 100, raises ValueError and changes nothing."""

        def columns() -> dict[str, object]:
            kept: dict[str, object] = {}
            for name, value in changes.items():  # one at a time, so the first fault is the one named
                sent = value if name in NAMES else None  # an unknown name is refused whatever it holds
                try:
                    limit = json.dumps({name: sent}, default=repr, allow_nan=False)
                except ValueError:  # JSON has no form for a nan or an infinity
                    raise ValueError(_starpulse_scheduler.limit_refusal(name, repr(value))) from None
                kept |= json.loads(_starpulse_scheduler.limits(limit))
            return kept

        self.log.set_limits(changes, columns)
