"""The port other features read GitHub data through: what the adapter's deliveries say about a commit."""

from typing import Protocol

__all__ = ["Facts"]


class Facts(Protocol):
    """What the GitHub adapter has taken in. A source that cannot be read reads as none, so a caller waits or polls on."""

    def completed_checks(self, repository: str, sha: str, after: float) -> list[tuple[str, float]]:
        """`(event, received_at)` of each `check_run` or `check_suite` completed on `sha` since `after`, oldest first."""
        ...

    def delivered(self, repository: str, sha: str, after: float) -> bool:
        """Whether any delivery about `sha` was taken in since `after`."""
        ...

    def deployment_states(self, repository: str, after: float) -> list[tuple[str, str, str]]:
        """`(sha, environment, state)` of each deployment status taken in since `after`, oldest first."""
        ...
