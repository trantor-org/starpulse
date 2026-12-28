"""What each finished scheduler run drew, as the `starpulse_autopilot_run*` series on the server's `/metrics`.

The loop counts a run and observes its duration and its peak CPU and memory, by tier, points and outcome, and its
process serves them (`event_log.metrics.series`). A task id is never a label.
"""

from prometheus_client import Counter, Histogram

from starpulse.contracts.values.store_values import Dimension
from starpulse.event_log.metrics import series

__all__ = ["RunMetrics"]

_LABELS = ("tier", "points", "outcome")
_SECONDS = (60, 300, 900, 1800, 3600, 7200, 14400, 28800, 86400)
_PERCENT = (1, 2, 5, 10, 20, 40, 60, 80, 100)


class RunMetrics:
    def __init__(self) -> None:
        self.registry = registry = series.registry("runs")
        self._runs = Counter("starpulse_autopilot_runs", "Scheduler runs that ended.", _LABELS, registry=registry)
        self._seconds = Histogram(
            "starpulse_autopilot_run_seconds",
            "Seconds a scheduler run lasted.",
            _LABELS,
            registry=registry,
            buckets=_SECONDS,
        )
        self._peak = {
            name: Histogram(
                f"starpulse_autopilot_run_peak_{name}_percent",
                f"Percent of {name} a scheduler run drew at its highest.",
                _LABELS,
                registry=registry,
                buckets=_PERCENT,
            )
            for name in (Dimension.CPU, Dimension.MEMORY)
        }

    def observe(self, tier: str, points: int, outcome: str, seconds: float, peak: dict[str, float]) -> None:
        """Count one ended run."""
        labels = (tier, str(points), outcome)
        self._runs.labels(*labels).inc()
        self._seconds.labels(*labels).observe(seconds)
        for name, histogram in self._peak.items():
            histogram.labels(*labels).observe(peak.get(name, 0.0))
