"""A line for a running session that has no inbox yet: a `session-line` entry of `machine:events`.

The bridge publishes it on the session's own subject, `starpulse.<board>.session.<session>.policy_line`, where the
session's consumer holds it until the session registers and delivery posts its text.
"""

from typing import TYPE_CHECKING

from starpulse.event_log.log import events

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import EventLog

__all__ = ["EVENT", "MACHINE"]

MACHINE = "session-line"
EVENT = "LINE_SENT"
_ACTOR = "starpulse/task-actor"


def publish(log: EventLog, session: str, text: str) -> bool:
    """Append `text` for `session` to `log`; False when the log refuses it."""
    return events.publish(MACHINE, EVENT, actor=_ACTOR, run=session, data={"text": text}, log=log) is not None
