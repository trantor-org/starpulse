"""The forge's URL translation, for a composition that builds a Board outside the runtime's own roots."""

from starpulse.contracts.pulls.pull_urls import Changes
from starpulse.github.adapters.outbound.github import GitHubAdapter

__all__ = ["FORGE_CHANGES"]

FORGE_CHANGES: Changes = GitHubAdapter()
