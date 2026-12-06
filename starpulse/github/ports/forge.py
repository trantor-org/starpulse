"""What a binding's action asks of a forge: the writes on a pull request. Each method is one forge call for one pull
request and raises `OSError` when the forge refuses it."""

from typing import Protocol

__all__ = ["Forge"]


class Forge(Protocol):
    def post_status(self, repo: str, sha: str, context: str, state: str, description: str | None) -> None:
        """Post `state` (`pending`, `success` or `failure`) under `context` on the commit `sha`."""
        ...

    def close_pull_request(self, repo: str, number: int, comment: str | None) -> None:
        """Close the pull request, after `comment` when there is one."""
        ...

    def enqueue_pull_request(self, repo: str, number: int) -> None:
        """Queue the pull request for merge once its required checks pass."""
        ...
