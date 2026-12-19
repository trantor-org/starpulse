"""`starpulse_machine_moves_total` and `starpulse_machine_move_seconds_total` of the machines that keep only their latest
event, counted as each move is recorded, by machine, state left (empty for a machine's first move) and state entered.

Each process that records a move counts it here; under `serve` prometheus_client keeps the counts in multiprocess
mode, so the Page API sums every process's on `/metrics`.
"""

from prometheus_client import CollectorRegistry, Counter

__all__ = ["add", "registry"]

registry = CollectorRegistry()
_LABELS = ["machine", "from_state", "to_state"]
_moves = Counter(
    "starpulse_machine_moves_total", "Moves recorded on the machines that keep only their latest event.", _LABELS,
    registry=registry,
)  # fmt: skip
_seconds = Counter(
    "starpulse_machine_move_seconds_total", "Seconds those machines spent in the state each move left.", _LABELS,
    registry=registry,
)  # fmt: skip


def add(machine: str, before: str, after: str, seconds: float) -> None:
    """Count one move of `machine` from `before` to `after` ('' when unknown), `seconds` after the one before."""
    _moves.labels(machine, before, after).inc()
    _seconds.labels(machine, before, after).inc(max(seconds, 0.0))
