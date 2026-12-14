"""How often each log follower woke, for `/metrics`: `starpulse_follower_wakes_total{child,follower}`.

The event log counts each wake of a process that named itself (`EventLog.keep_wakes`) in `WAKES`; under `serve`
prometheus_client keeps it in multiprocess mode, so the Page API serves every child's counts."""

from prometheus_client import CollectorRegistry, Counter

__all__ = ["NAME", "WAKES", "registry"]

NAME = "starpulse_follower_wakes_total"
registry = CollectorRegistry()
WAKES = Counter(NAME, "Wakes of a log follower thread", ["child", "follower"], registry=registry)
