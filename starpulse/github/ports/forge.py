"""What a binding's action asks of a forge: the writes on a pull request. Each method is one forge call for one pull
request and raises `OSError` when the forge refuses it."""

from typing import Protocol

__all__ = ["Branches", "Forge"]


class Forge(Protocol):
    def post_status(self, repo: str, sha: str, context: str, state: str, description: str | None) -> None:
        """Post `state` (`pending`, `success` or `failure`) under `context` on the commit `sha`."""
        ...

    def close_pull_request(self, repo: str, number: int, comment: str | None) -> None:
        """Close the pull request, after `comment` when there is one."""
        ...

    def merge_pull_request(self, repo: str, number: int) -> None:
        """Squash-merge the pull request now; the forge refuses it while branch protection is unmet."""
        ...


class Branches(Protocol):
    """What a task's unfinished work asks of a forge: a read."""

    def unmerged_branches(self, repo: str, prefix: str) -> list[str]:
        """The pushed branches whose name starts with `prefix` and hold commits not on the default branch."""
        ...
