"""How often each log follower woke, for `/metrics`: `starpulse_follower_wakes_total{child,follower}`.

The event log counts each wake of a process that named itself (`EventLog.keep_wakes`) in `WAKES`, and that process's
process serves its counts (`series`)."""

from prometheus_client import Counter

from starpulse.event_log.metrics import series

__all__ = ["NAME", "WAKES", "registry"]

NAME = "starpulse_follower_wakes_total"
registry = series.registry("follower_wakes")
WAKES = Counter(NAME, "Wakes of a log follower thread", ["child", "follower"], registry=registry)
