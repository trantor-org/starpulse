"""`starpulse_sieve_events_total{adapter,rule,stage}`: what each sieve stage did with the events it saw.

A stage drops an event, keeps it whole, or projects it to the fields its adapter declares: the intake receiver counts
the events it refuses (`undeclared`, `invalid`) and those it publishes (`kept`, `projected`) under the declared event
type, and the task actor counts the events its check before the lock drops or lets through. A burst from one source is a
rate on one `adapter`. Every label value is an adapter, a declared event type or a check's own name: a task or a session
is never one, so the series count stays bounded.

Under `serve` each process counts into the multiprocess files its siblings share, and the Page API serves the sum. What
the NATS server drops by a consumer's filter never reaches Python: those come from the consumer series beside it.
"""

from prometheus_client import Counter

__all__ = ["DROPPED", "KEPT", "PROJECTED", "count"]

DROPPED, KEPT, PROJECTED = "dropped", "kept", "projected"

_events = Counter(
    "starpulse_sieve_events_total",
    "Events each sieve stage dropped, kept whole or projected to declared fields, by adapter and rule",
    ["adapter", "rule", "stage"],
)


def count(adapter: str, rule: str, stage: str) -> None:
    """Count one event `adapter`'s `rule` took the `stage` outcome for: dropped, kept or projected."""
    _events.labels(adapter, rule, stage).inc()
