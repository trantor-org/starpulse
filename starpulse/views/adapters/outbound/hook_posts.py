"""The hook posts no session row follows, as `starpulse_harness_hooks_unrecorded_total{reason}` on `/metrics`:
`unknown_session`, a post naming a session StarPulse does not know, and `unreadable`, a body it cannot read."""

from prometheus_client import CollectorRegistry, Counter, generate_latest

_registry = CollectorRegistry()
_unrecorded = Counter(
    "starpulse_harness_hooks_unrecorded_total",
    "Harness hook posts that recorded nothing, by reason",
    ["reason"],
    registry=_registry,
)
for _reason in ("unknown_session", "unreadable"):
    _unrecorded.labels(_reason)  # a series from the start, so `increase()` sees the first post


def unrecorded(reason: str) -> None:
    _unrecorded.labels(reason).inc()


def exposition() -> str:
    return generate_latest(_registry).decode()
