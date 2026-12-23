"""What the task actor, the Board and Views judge a pull request on: its forge-neutral verdicts, and no field of a forge."""

from dataclasses import dataclass
from typing import Literal

__all__ = ["ReviewThread", "Standing", "Verdicts"]


@dataclass(frozen=True)
class Standing:
    """Where one pull request stands, without its verdicts."""

    state: Literal["open", "merged", "closed"]
    head_branch: str


@dataclass(frozen=True)
class ReviewThread:
    """One review conversation, keyed by its first comment as the forge's deliveries name it."""

    id: str
    author: str | None


@dataclass(frozen=True)
class Verdicts:
    """One pull request's verdicts as its forge adapter last answered them: a closed record, so a forge's own field
    (a per-check result, a required set, a changed file) has no place in it."""

    state: Literal["open", "merged", "closed"]
    draft: bool
    head_sha: str
    head_branch: str
    checks: Literal["pending", "passed", "failing"]
    """Whether the checks the forge requires on the head passed, failed or are still pending."""
    settled: bool
    """False until every required check has finished, so a failure is final only once it is settled."""
    conflict: Literal["mergeable", "conflicted", "unknown"]
    threads: tuple[ReviewThread, ...]
    """The unresolved review conversations."""
    merge_commit: str | None
    merged_at: str | None
    base_branch: str
    """The branch it merges into."""
