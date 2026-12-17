"""What Pulls asks of a forge. A forge adapter answers each port; every method is one question about one pull request or
repository and raises `OSError` when the forge refuses it or cannot be reached. `Commits` is declared beside the pin rule
that asks it, since the model sits below the ports."""

from typing import Protocol

from starpulse.contracts.adapters import ChangeRef
from starpulse.pulls.model.pins import Commits
from starpulse.pulls.model.verdicts import Verdicts

__all__ = ["Branches", "Changes", "Commits", "Forge", "ForgeReads", "PullMissing"]


class PullMissing(OSError):
    """The forge does not know the pull request."""


class Forge(Protocol):
    """What a binding's action asks of a forge: the writes on a pull request."""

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


class Changes(Protocol):
    """What a link asks of a forge: the one place a URL turns into a change reference and back."""

    def change_ref(self, url: str) -> ChangeRef:
        """The change `url` names; raises `ValueError` for a URL this forge does not own."""
        ...

    def change_url(self, ref: ChangeRef) -> str:
        """The URL of the change `ref` names; raises `ValueError` for an id this forge does not own."""
        ...


class ForgeReads(Protocol):
    """What a settle or a link write asks of a forge: one pull request as it stands now."""

    def verdicts(self, repo: str, number: int) -> Verdicts:
        """The pull request's verdicts read from the forge now; raises `PullMissing` for one the forge does not know. An end the forge reports (a merge or a close) is also
        posted as its `pull-request` event under the id the forge's own delivery would have had, so a late delivery
        appends nothing."""
        ...
