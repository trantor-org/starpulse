"""How often each log follower woke and how many of those wakes moved no events head, for `/metrics`:
`starpulse_follower_wakes_total{child,follower,head_moved}`.

The event log counts each wake of a process that named itself (`EventLog.keep_wakes`) in `WAKES`; under `serve`
prometheus_client keeps it in multiprocess mode, so the Page API serves every child's counts. A follower on a quiet
wake did a pass that read nothing new."""

from prometheus_client import CollectorRegistry, Counter

__all__ = ["NAME", "WAKES", "registry"]

NAME = "starpulse_follower_wakes_total"
registry = CollectorRegistry()
WAKES = Counter(NAME, "Wakes of a log follower thread", ["child", "follower", "head_moved"], registry=registry)
