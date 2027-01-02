"""Pin bumps: which parent merge applies a merge in a repository the parent pins as a submodule.

A `[[repos]]` entry says a repository's merges reach live state through the parent's pin bump: the parent merge whose
submodule pointer first contains the child's merge commit. `link` finds that merge; the pointer and containment
reads are the commits port's, which `GitHub` answers and memoizes (a commit's pointer and a pair of commits never
change), and the caller runs `link` on the timer that projects pull requests, never under the feed's lock. The answers
are saved with the Board (`answers`), and `GitHub` takes them back before its first read (`saved`), whoever makes it,
so a restart asks GitHub for none of them again.
"""

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from importlib import metadata
from typing import Any, Protocol

from starpulse.contracts.pulls.pull_urls import Changes, pull_url

__all__ = ["Commits", "LiveBuild", "Pins", "Repo", "UnreadPins", "as_linked", "build_commit", "link", "running_commit"]


@dataclass(frozen=True)
class Repo:
    """A repository whose merges reach live state through the parent's pin bump (`[[repos]]`)."""

    name: str
    """The repository's name as its pull request links spell it, without the owner."""
    path: str
    """Where the parent repository holds it as a submodule."""


@dataclass(frozen=True)
class LiveBuild:
    """The repository the running build comes from and a read of the commit that build is at."""

    repo: str
    commit: Callable[[], str | None]


_BUILD_COMMIT = re.compile(r"\+g([0-9a-f]{7,40})(?:\.|$)")


def build_commit(version: str) -> str | None:
    """The commit a build was made at: the `g<sha>` in its PEP 440 local version (`0.4.0.post3+g1a2b3c4`), or None."""
    found = _BUILD_COMMIT.search(version)
    return found[1] if found else None


@cache
def running_commit() -> str | None:
    """The commit this process's build is at, read once: a reload that does not restart it keeps the code it imported."""
    return build_commit(metadata.version("starpulse"))


def as_linked(changes: Changes, record: Mapping[str, Any]) -> dict[str, Any]:
    """A store record as `link` reads a pull request."""
    return {
        "url": pull_url(changes, record["repo"], record["number"]),
        "repo": record["repo"],
        "merged": record["state"] == "MERGED",
        "merge_sha": record["verdict"]["merge_commit"] or None,
        "merged_at": record["verdict"]["merged_at"],
    }


class Commits(Protocol):
    """What the pin rule asks of a forge: the submodule pointer at a commit, whether one commit contains another, and
    which merges changed a path. Pulls' forge port for it (`pulls.ports.forge`); declared here because the model sits below the ports."""

    def pointer(self, repo: str, sha: str, path: str) -> str | None:
        """The commit the repository (`owner/name`) pins at submodule `path` as of `sha`, None when unreadable."""
        ...

    def reaches(self, repo: str, sha: str, pointer: str) -> bool:
        """Whether commit `pointer` of the repository contains `sha`."""
        ...

    def bumps(self, owner: str, path: str, pinned: Collection[str]) -> Sequence[Mapping]:
        """The merged pull requests that changed `path`, in `owner`'s repositories but those named in `pinned`, each as
        `link` reads one."""
        ...


class Pins(Commits, Protocol):
    """The commits port, and the reads of the default branch's head and of the reads that failed."""

    def head(self, repo: str) -> str | None: ...

    def failing(self) -> list[str]: ...

    def answers(self) -> Mapping[str, object]:
        """The answers read so far, saved with the Board."""
        ...


class UnreadPins:
    """The pins of a composition that hands in no forge: nothing is read, so a pin rule holds its dependents."""

    def pointer(self, repo: str, sha: str, path: str) -> str | None:
        return None

    def reaches(self, repo: str, sha: str, pointer: str) -> bool:
        return False

    def bumps(self, owner: str, path: str, pinned: Collection[str]) -> Sequence[Mapping]:
        return []

    def head(self, repo: str) -> str | None:
        return None

    def failing(self) -> list[str]:
        return []

    def answers(self) -> Mapping[str, object]:
        return {}


def link(
    pulls: Mapping[str, Mapping],
    repos: Sequence[Repo],
    commits: Commits,
) -> dict[str, dict]:
    """`pulls` (records by URL) with `applied_by` on each merged pull request of a declared repository.

    `applied_by` is the merge commit of the earliest later merge in any other repository whose submodule pointer at
    the declared path contains the child's merge commit, or None while no such merge exists. `commits` answers the
    pointer a parent pins and whether it contains the child's merge.
    """
    pinned = {repo.name: repo.path for repo in repos}

    def path_of(repo: str) -> str | None:
        return pinned.get(repo) or pinned.get(repo.partition("/")[2])

    merged = sorted(
        (
            record
            for record in pulls.values()
            if record.get("merged") and record.get("merge_sha") and record.get("merged_at")
        ),
        key=lambda record: record["merged_at"],
    )
    parents = [record for record in merged if path_of(record["repo"]) is None]
    out = {url: dict(record) for url, record in pulls.items()}
    for child in merged:
        if (path := path_of(child["repo"])) is None:
            continue
        applied = None
        for parent in parents:
            if parent["merged_at"] < child["merged_at"]:
                continue
            at_parent = commits.pointer(parent["repo"], parent["merge_sha"], path)
            if at_parent and commits.reaches(child["repo"], child["merge_sha"], at_parent):
                applied = parent["merge_sha"]
                break
        out[child["url"]]["applied_by"] = applied
    return out
