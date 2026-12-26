"""Board-write durations as a Prometheus histogram, so a slow write alerts instead of waiting for an agent to notice.

`starpulse_write_duration_seconds{route,step}` holds, for every write, the seconds each of its `write_steps` took
(`queue`, the steps the board code marks, `answer`) and, as `step="total"`, the seconds from its arrival to its answer.
`route` is the OpenAPI operation (`PATCH /api/v1/tasks/{id}`), never the path, so a task id never becomes a label; a write served outside a traced
route (a bare test app) reads `other`.
"""

from prometheus_client import CollectorRegistry, Histogram, generate_latest

from starpulse.board.model import write_steps

#: From a fast write's milliseconds to the minutes a write stalled behind the store took on 2026-11-29 (178 s).
BUCKETS = (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60, 120, 300)

_registry = CollectorRegistry()
_durations = Histogram(
    "starpulse_write_duration_seconds",
    "Seconds each step of a board write took, and its total from arrival to answer, by OpenAPI operation",
    ["route", "step"],
    buckets=BUCKETS,
    registry=_registry,
)


def observe(route: str, arrived: float, steps: list[tuple[str, float]]) -> None:
    """Observes the write to `route` that arrived at the monotonic time `arrived` and ended each of `steps` at its time."""
    for name, seconds in write_steps.spans(arrived, steps):
        _durations.labels(route, name).observe(seconds)
    _durations.labels(route, "total").observe(steps[-1][1] - arrived)


def exposition() -> str:
    return generate_latest(_registry).decode()
