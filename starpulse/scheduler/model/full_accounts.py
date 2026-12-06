"""Whether Claude sessions may start on an account at its usage cap: a row in the history store, off unless it says `true`."""

import logging

from starpulse.event_log.event_log import EventLog

logger = logging.getLogger(__name__)

KEY = "scheduler.full_accounts"


class FullAccountsSetting:
    """The flag in the store; a missing or unreadable row reads as off, which keeps today's refusal at the cap."""

    def __init__(self, log: EventLog) -> None:
        self.log = log

    def get(self) -> bool:
        try:
            return self.log.setting(KEY) is True
        except Exception as exc:
            logger.warning("StarPulse scheduler: reading %s failed: %s", KEY, exc)
            return False

    def set(self, value: bool) -> None:
        self.log.set_setting(KEY, value)
