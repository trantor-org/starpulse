"""Scheduler keys in the `state` bucket that a restart restores: in-flight runs (a stopped one marked), start times, last sample.

A key is written only when it changed, since every write wakes the processes that follow it. The sample's time and the
host's load percentages move on every pass, so only a session or review count or a limit changing, a dimension
becoming full or ceasing to be, or the first pass since a start was wanted writes it. That last write moves the
sample's time past the want, which is how the not-sampling alert tells a running scheduler from a stopped one.
"""

import json
import logging
from collections.abc import Mapping
from typing import Any

from starpulse.event_log.asks import start_requests
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.scheduler.model.capacity_limits import NAMES

logger = logging.getLogger(__name__)

INFLIGHT_KEY = "scheduler.inflight"
STARTS_KEY = start_requests.STARTS  # the task actor drops a withdrawn pick's time from it
SAMPLE_KEY = "scheduler.sample"
#: Each harness the loop holds admission for, to `{until, reason}`: Sessions' admission reads it too.
HARNESS_HOLDS_KEY = "scheduler.harness_pauses"
#: Seconds a start record blocks another admission when in-flight restore missed.
START_COOLDOWN = 15 * 60
#: The `reason` of a hold for want of usage.
USAGE_LIMIT = "usage limit"


def holds_of(raw: Any) -> dict[str, dict[str, Any]]:
    """The harness holds that `raw`, the value kept under `HARNESS_HOLDS_KEY`, records."""
    if not isinstance(raw, dict):
        return {}
    return {
        name: {"until": float(row["until"]), "reason": str(row.get("reason") or USAGE_LIMIT)}
        for name, row in raw.items()
        if isinstance(name, str) and isinstance(row, dict) and isinstance(row.get("until"), (int, float))
    }


class SchedulerState:
    """JSON values under `state` bucket keys; a bucket that cannot be read or written is skipped, never raised."""

    def __init__(self, state: Bucket) -> None:
        self.state = state
        self._written: dict[str, str] = {}

    def load(self, key: str) -> Any | None:
        try:
            return kept.load(self.state, key)
        except Exception as exc:
            logger.warning("scheduler state: reading %s failed: %s", key, exc)
            return None

    def save(self, key: str, value: Any, compared: Any = None) -> None:
        """Keep `value` under `key` unless `compared`, by default `value` itself, is what the last write here had."""
        try:
            mark = json.dumps(value if compared is None else compared, sort_keys=True)
            if self._written.get(key) == mark:
                return
            kept.keep(self.state, key, value)
            self._written[key] = mark
        except Exception:
            logger.exception("scheduler state: cannot write %s", key)

    def harness_holds(self) -> dict[str, dict[str, Any]]:
        """Each harness hold kept, one that has run out included until the loop drops it."""
        return holds_of(self.load(HARNESS_HOLDS_KEY))

    def inflight(self) -> dict[str, dict[str, Any]]:
        raw = self.load(INFLIGHT_KEY)
        return raw if isinstance(raw, dict) else {}

    def save_inflight(self, rows: Mapping[str, Mapping[str, Any]]) -> None:
        self.save(INFLIGHT_KEY, dict(rows))

    def starts(self) -> dict[str, float]:
        raw = self.load(STARTS_KEY)
        if not isinstance(raw, dict):
            return {}
        try:
            times = {task: float(at) for task, at in raw.items()}
        except TypeError, ValueError:
            return {}
        self._written[STARTS_KEY] = json.dumps(times, sort_keys=True)
        return times

    def save_starts(self, rows: Mapping[str, float]) -> dict[str, float]:
        """Keep `rows`, less each time another process dropped since the last read or write here, and answer them."""
        stored = self.load(STARTS_KEY)
        kept_times = dict(rows)
        if isinstance(stored, dict):  # an unreadable bucket drops nothing
            last = json.loads(self._written.get(STARTS_KEY, "{}"))
            kept_times = {task: at for task, at in rows.items() if task in stored or last.get(task) != at}
        self.save(STARTS_KEY, kept_times)
        return kept_times

    def sample(self) -> tuple[list[dict[str, Any]], float] | None:
        raw = self.load(SAMPLE_KEY)
        if not isinstance(raw, dict) or "readings" not in raw or "at" not in raw:
            return None
        readings, at = raw["readings"], raw["at"]
        if not isinstance(readings, list):
            return None
        try:
            return readings, float(at)
        except TypeError, ValueError:
            return None

    def save_sample(self, readings: list[dict[str, Any]], at: float) -> None:
        compared = [
            [row["name"], row["limit"], row["use"] >= row["limit"], None if row["name"] in NAMES else row["use"]]
            for row in readings
        ]
        # only a want the pass's time covers: one recorded later in the pass must still count as new to the next
        try:
            wants = [row["at"] for row in start_requests.waiting(self.state).values()]
        except Exception as exc:
            logger.warning("scheduler state: reading %s failed: %s", start_requests.WAITING, exc)
            wants = []
        answered = max((want for want in wants if want <= at), default=None)
        self.save(SAMPLE_KEY, {"readings": readings, "at": at}, [compared, answered])
