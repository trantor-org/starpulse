"""The cases sessions fold, as Prometheus series: a case is the skill one session executed on one task, and it keeps no row.

Each case that performed an Activity is observed once, as its session's fold ends it: `starpulse_skill_cases_total
{skill,outcome}` counts it (`finished` when another skill loaded or another task was named, `unfinished` when its
session ended first), `starpulse_skill_case_seconds{skill}` and `starpulse_skill_case_activities{skill}` hold its length
in seconds and in Activities, and `starpulse_skill_activity_total{skill,activity}` counts each Activity it performed.
"""

from collections.abc import Iterable
from typing import Any

from prometheus_client import Counter, Histogram, generate_latest

from starpulse.event_log.metrics import series

__all__ = ["exposition", "observe"]

_registry = series.registry("skill_cases")
_cases = Counter(
    "starpulse_skill_cases_total", "Skill cases ended, by skill and outcome", ["skill", "outcome"], registry=_registry
)
_seconds = Histogram(
    "starpulse_skill_case_seconds",
    "Seconds from a skill case's first step to its last, by skill",
    ["skill"],
    buckets=(1, 10, 30, 60, 120, 300, 600, 1800, 3600),
    registry=_registry,
)
_counts = Histogram(
    "starpulse_skill_case_activities",
    "Activities a skill case performed, adjacent repeats collapsed, by skill",
    ["skill"],
    buckets=(1, 2, 3, 5, 8, 13, 21, 34, 55),
    registry=_registry,
)
_activities = Counter(
    "starpulse_skill_activity_total",
    "Activities skill cases performed, adjacent repeats collapsed, by skill and activity",
    ["skill", "activity"],
    registry=_registry,
)


def observe(cases: Iterable[dict[str, Any]], unfinished: bool) -> None:
    """Record each of `cases` that performed an Activity, as `unfinished` or finished."""
    for case in cases:
        if not case["activities"]:
            continue
        skill = case["skill"]
        _cases.labels(skill, "unfinished" if unfinished else "finished").inc()
        _seconds.labels(skill).observe(case["ended_at"] - case["started_at"])
        _counts.labels(skill).observe(len(case["activities"]))
        for activity in case["activities"]:
            _activities.labels(skill, activity).inc()


def exposition() -> bytes:
    """The series in the Prometheus text format."""
    return generate_latest(_registry)
