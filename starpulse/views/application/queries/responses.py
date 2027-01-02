"""The read routes' bodies and statuses: each takes the stores it reads and answers `(bytes, status)`."""

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from starpulse.history.model.spend import PEER_HOURS
from starpulse.views.model.encoding import encode

logger = logging.getLogger(__name__)

_NO_TELEMETRY = "this instance receives no harness telemetry, so it cannot report spend"
_UNREADABLE = "the telemetry log cannot be read"

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.views.ports.signal_folds import SignalFoldReader


def task_spend_body(
    telemetry: SignalFoldReader | None, task: str, now: float, named: Mapping[str, Any]
) -> tuple[bytes, int]:
    """The body and status of `task`'s spend read, whose kind, size and labels are `named`: the database assembles the
    body; no telemetry is 501, and a database that cannot be read 503."""
    if telemetry is None:
        return encode("error", {"error": _NO_TELEMETRY}), 501
    try:
        return telemetry.spend_reply(task, now - PEER_HOURS * 3600, named).encode(), 200
    except Exception as exc:  # the event log's database is unreachable
        logger.warning("spend: task %s unreadable: %s", task, exc)
        return encode("error", {"error": _UNREADABLE}), 503
