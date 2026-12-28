"""The session caps an operator sets from StarPulse Admin: one column per harness of `scheduler_settings`, which override the
`[scheduler]` limits in `starpulse.toml` until cleared. The loop reads them on every pass, so a change needs no restart."""

import json
import logging

import _starpulse_scheduler

from starpulse.contracts.sessions.harness import Harness
from starpulse.event_log.log.event_log import EventLog
from starpulse.scheduler.model.changes import record

logger = logging.getLogger(__name__)


class SessionCapSetting:
    """Each harness's cap in the store, or none: a harness with none, or one that cannot be read, keeps the config limit."""

    def __init__(self, log: EventLog) -> None:
        self.log = log

    def get(self, harness: str) -> int | None:
        if harness not in Harness:
            return None
        try:
            return self.log.scheduler_settings().session_cap(harness)
        except Exception as exc:  # an unreadable cap is none; the config limit still holds
            logger.warning("StarPulse scheduler: reading the session cap failed: %s", exc)
            return None

    def set(self, harness: str, value: object) -> None:
        """Keep `value` as `harness`'s cap, or with None clear it; anything but a whole number above zero raises
        ValueError and changes nothing."""
        harness = Harness(harness)
        old = self.get(harness)

        def columns() -> dict[str, object]:
            try:
                cap = json.dumps(value, default=repr, allow_nan=False)
            except ValueError:  # JSON has no form for a nan or an infinity
                raise ValueError(_starpulse_scheduler.cap_refusal(repr(value))) from None
            return json.loads(_starpulse_scheduler.session_cap(harness.value, cap))

        self.log.set_session_cap(harness, value, columns)
        record(self.log, "session_cap", old, value, harness=harness.value)
