"""A pull request's head, and whether it merges into its base's tip, asked of a local clone with `git`.

Neither spends a GitHub API call: a head is read with a dry-run `git fetch` of the clone's `origin`, a merge is judged
with `git merge-tree`, and a commit the clone lacks is fetched from `origin` by SHA."""

import logging
import os
import subprocess
from collections.abc import Callable, Iterable, Mapping
from functools import partial

__all__ = ["LocalMerges"]

logger = logging.getLogger(__name__)

_GIT_TIMEOUT_S = 120.0
#: `git merge-tree`'s exit for a clean merge and for a conflict; any other is an error.
_ANSWERS = {0: "MERGEABLE", 1: "CONFLICTING"}


def _git(clone: str, *args: str) -> subprocess.CompletedProcess[str]:
    argv = ["git", "-C", clone, *args]
    try:
        return subprocess.run(  # noqa: S603
            argv,
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_TIMEOUT_S,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired as expired:
        # a hung call is a failed one, so it keeps only its own head's answer back
        return subprocess.CompletedProcess(argv, 124, "", str(expired))


def _has(clone: str, commit: str) -> bool:
    return not _git(clone, "cat-file", "-e", f"{commit}^{{commit}}").returncode


class LocalMerges:
    """The clones in `clones`, an `owner/name` to the path of a clone whose `origin` is that repository."""

    def __init__(self, clones: Mapping[str, str]) -> None:
        self._clones = clones

    def heads(self, otherwise: Callable[[str, int], str]) -> Callable[[str, int], str]:
        """What reads a pull request's head: `origin` of its repository's clone, and `otherwise` for a repository with no
        clone. A read `origin` does not answer, or has no head ref for, raises `OSError`."""

        def head(repository: str, number: int) -> str:
            if (clone := self._clones.get(repository)) is None:
                return otherwise(repository, number)
            # `fetch` asks `origin` for this ref alone, where `ls-remote` is sent every ref and filters them here. The dry
            # run writes neither the ref named nor `FETCH_HEAD`, which concurrent reads would share.
            refspec = f"+refs/pull/{number}/head:refs/starpulse/head"
            done = _git(clone, "fetch", "--dry-run", "--porcelain", "--no-tags", "--no-auto-gc", "origin", refspec)
            if done.returncode:
                raise OSError(done.stderr.strip())
            return done.stdout.split()[2]  # `* <old> <new> <ref>`

        return head

    def at(self, repository: str, tip: str, heads: Iterable[str]) -> Callable[[str], str | None] | None:
        """What answers for each of `heads` whether it merges into `tip`, after fetching the commits the clone lacks;
        None for a repository with no clone."""
        if (clone := self._clones.get(repository)) is None:
            return None
        for commit in (tip, *heads):
            if not _has(clone, commit):
                # one at a time, so a commit that cannot be fetched keeps only its own answer back
                _git(clone, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--no-auto-gc", "origin", commit)
        return partial(self._answer, clone, tip)

    def _answer(self, clone: str, tip: str, head: str) -> str | None:
        # `merge-tree` exits 1, its answer for a conflict, for a commit the clone lacks
        if missing := [commit for commit in (tip, head) if not _has(clone, commit)]:
            logger.warning("no answer whether %s merges into %s: %s lacks %s", head, tip, clone, ", ".join(missing))
            return None
        # GitHub follows no rename: a pull request renaming a file its base edited conflicts there
        done = _git(clone, "merge-tree", "--write-tree", "--no-messages", "-X", "no-renames", tip, head)
        if done.returncode not in _ANSWERS:
            logger.warning("git merge-tree %s %s in %s: %s", tip, head, clone, done.stderr.strip())
        return _ANSWERS.get(done.returncode)
