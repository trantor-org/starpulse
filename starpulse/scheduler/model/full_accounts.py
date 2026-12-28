"""Whether Claude sessions may start on an account at its usage cap: a column of `scheduler_settings`, off unless it says true."""

import logging

from starpulse.event_log.log.event_log import EventLog

logger = logging.getLogger(__name__)


class FullAccountsSetting:
    """The flag in the store; a missing or unreadable row reads as off, which keeps today's refusal at the cap."""

    def __init__(self, log: EventLog) -> None:
        self.log = log

    def get(self) -> bool:
        try:
            return self.log.scheduler_settings().full_accounts
        except Exception as exc:
            logger.warning("StarPulse scheduler: reading the full-accounts flag failed: %s", exc)
            return False

    def set(self, value: bool) -> None:
        self.log.put_scheduler_settings(full_accounts=value)
