"""The board audit's costly-transition series, `starpulse_skill_agent_seconds_total{kind,size,skill}` and
`starpulse_skill_tasks_total{kind,size,skill}`: the agent seconds charged to each skill machine within a task's kind and
size, and the tasks that entered it. The session totals ride beside them: `starpulse_activity_calls_total{activity}`,
the main thread's calls per activity, and `starpulse_session_first_request_tokens`, a histogram of the prompt each
session's first main request held. The session ledger adds what each fold gains (`signal_folds.counting`); under `serve`
prometheus_client keeps them in multiprocess mode, so the Page API serves them on `/metrics`. Labels are the board's declared kinds, sizes and skill
machines and the activity names only, so the series count stays bounded."""

from collections.abc import Mapping

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest

__all__ = ["add", "add_session", "exposition"]

_registry = CollectorRegistry()
_LABELS = ["kind", "size", "skill"]
_seconds = Counter(
    "starpulse_skill_agent_seconds_total",
    "Agent seconds charged to a skill, by kind, size and skill",
    _LABELS,
    registry=_registry,
)
_tasks = Counter(
    "starpulse_skill_tasks_total", "Tasks that entered a skill, by kind, size and skill", _LABELS, registry=_registry
)
_calls = Counter("starpulse_activity_calls_total", "Main-thread calls per activity", ["activity"], registry=_registry)
_prompts = Histogram(
    "starpulse_session_first_request_tokens",
    "Prompt tokens of each session's first main-thread request",
    buckets=(10_000, 20_000, 30_000, 35_000, 40_000, 50_000, 75_000, 100_000, 150_000, 200_000),
    registry=_registry,
)


def add_session(calls: Mapping[str, int], prompt: int | None) -> None:
    """Adds the calls per activity a session gained and, once per session, the prompt of its first main request."""
    for activity, n in calls.items():
        _calls.labels(activity).inc(n)
    if prompt is not None:
        _prompts.observe(prompt)


def add(increase: Mapping[tuple[str, int, str], tuple[float, int]]) -> None:
    """Adds each cell's agent seconds and newly entered tasks, as `cells.cost_increase` returns them."""
    for (kind, size, skill), (seconds, entered) in increase.items():
        _seconds.labels(kind, str(size), skill).inc(seconds)
        _tasks.labels(kind, str(size), skill).inc(entered)


def exposition() -> str:
    return generate_latest(_registry).decode()
