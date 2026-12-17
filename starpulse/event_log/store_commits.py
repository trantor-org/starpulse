"""`starpulse_store_commits_total`: the commits of the store, counted by every process that opens an engine on it.

Under `serve` prometheus_client keeps it in multiprocess mode, so the Page API serves the sum of every child's commits."""

from prometheus_client import Counter

__all__ = ["COMMITS"]

COMMITS = Counter("starpulse_store_commits_total", "Commits of the event store")
