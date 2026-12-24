"""`starpulse_store_commits_total`: the commits of the store, counted by every process that opens an engine on it.

Under `serve` each process serves its own commits (`series`), so the store's commits are their sum."""

from prometheus_client import Counter

__all__ = ["COMMITS"]

COMMITS = Counter("starpulse_store_commits_total", "Commits of the event store")
