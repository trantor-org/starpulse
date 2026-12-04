"""Whose fault a late or missing delivery is: GitHub's log of the attempts at one delivery against the inbox's row for it."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from starpulse.github.model.reconcile import epoch

__all__ = ["OURS_S", "blame", "stamped"]

#: How long after GitHub's first attempt a saved row may be before the wait is ours: the listener saves before it answers.
OURS_S = 10.0
_GREGORIAN_OFFSET = 0x01B21DD213814000  # 100 ns ticks from 1582-10-15, a version 1 UUID's epoch, to 1970-01-01


def stamped(guid: str) -> float:
    """When GitHub made the delivery, from its version 1 `X-GitHub-Delivery` id, as Unix seconds; raises `ValueError` for any other id."""
    made = UUID(guid)
    if made.version != 1:
        raise ValueError(f"{guid} is not a version 1 id, so it carries no time")
    return (made.time - _GREGORIAN_OFFSET) / 1e7


def blame(attempts: Sequence[dict[str, Any]], received_at: float | None, made_at: float) -> str:
    """`us:` or `them:` and the numbers behind it, for a delivery GitHub made at `made_at`, whose attempts GitHub lists and
    whose row the inbox saved at `received_at` (None for no row). GitHub's own wait before a first attempt, or no attempt
    at all, is theirs; a first attempt the listener refused, answered with no row to show for it, or saved late is ours."""
    if not attempts:
        return "them: GitHub's log lists no attempt at it"
    first = min(attempts, key=lambda attempt: epoch(attempt["delivered_at"]))
    sent = epoch(first["delivered_at"])
    at = datetime.fromtimestamp(sent).astimezone().strftime("%H:%M:%S")
    if not 200 <= first["status_code"] < 300:
        return f"us: answered {first['status_code']} to GitHub's first attempt at {at}, and GitHub does not retry"
    if received_at is None:
        return f"us: answered {first['status_code']} to GitHub's first attempt at {at}, yet the inbox holds no row"
    if received_at - sent > OURS_S:
        return f"us: saved {received_at - sent:.0f}s after GitHub's first attempt at {at}"
    return (
        f"them: GitHub first attempted it {sent - made_at:.0f}s after stamping it; "
        f"we answered {first['status_code']} in {first['duration']}s and saved it {received_at - sent:.1f}s later"
    )
