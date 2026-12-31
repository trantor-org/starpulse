"""The sessions closed to be reopened with their next turn, as one that takes no message while it runs is: that close is
not the session's end. Kept in the state bucket, as the process that reopens one need not be the one watching it."""

import logging
import time
from collections.abc import Generator
from contextlib import contextmanager

from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.sessions import helpers
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket

logger = logging.getLogger(__name__)

_REOPENED = "reopened"
#: How long a reopen counts as under way, so one whose process died hides no end after it.
_UNDER_WAY_S = 120.0


def _keep(state: Bucket, session: str, *, done: bool) -> None:
    try:
        kept.keep_entry(state, _REOPENED, session, {"at": time.time(), "done": done})
    except Unavailable:  # a reopen never waits on this, as a start does not on why it was made
        logger.warning("that session %s is being reopened was not kept", session, exc_info=True)


@contextmanager
def reopening(state: Bucket, session: str) -> Generator[None]:
    """Hold `session` as being reopened, from before its close until its start is over, however that went. The close
    ends its process and the background helpers in it, so those are forgotten."""
    _keep(state, session, done=False)
    try:
        helpers.cleared(state, session)
    except Unavailable:
        logger.warning("the helpers of session %s were not forgotten", session, exc_info=True)
    try:
        yield
    finally:
        _keep(state, session, done=True)


def since(state: Bucket, session: str, began: float) -> bool:
    """Whether `session` is being reopened, or was at or after `began`."""
    row = kept.load(state, kept.key(_REOPENED, session))
    return bool(row) and (row["at"] >= began or (not row["done"] and time.time() - row["at"] < _UNDER_WAY_S))
