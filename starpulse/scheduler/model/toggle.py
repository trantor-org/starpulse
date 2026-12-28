"""The scheduler's on/off switch: a column of `scheduler_settings`, so a restart keeps it and flipping it needs no config edit."""

import logging
import time

from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.schema.stamps import utc
from starpulse.scheduler.model.changes import record

logger = logging.getLogger(__name__)

#: The switch's file before it moved into the store; `starpulse migrate` imports a file by this name once.
TOGGLE_FILE = "starpulse-scheduler.json"


class Toggle:
    """Whether the scheduler admits tasks: the flag in the store, off unless it says `true`.

    A missing or unreadable setting leaves it off, so a fresh install admits nothing until the operator turns it on.
    """

    def __init__(self, log: EventLog) -> None:
        self.log = log

    def get(self) -> bool:
        try:
            return self.log.scheduler_settings().enabled
        except Exception as exc:  # fail closed: an unreadable switch is off
            logger.warning("scheduler toggle: reading the switch failed: %s", exc)
            return False

    def set(self, value: bool) -> None:
        old = self.get()
        self.log.put_scheduler_settings(enabled=value, enabled_on=utc(time.time()))
        record(self.log, "enabled", old, value)
