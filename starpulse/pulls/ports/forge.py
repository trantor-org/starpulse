"""What Pulls asks of a forge. A forge adapter answers each port; every method is one question about one pull request or
repository and raises `OSError` when the forge refuses it or cannot be reached. `Commits` is declared beside the pin rule
that asks it, since the model sits below the ports."""

from collections.abc import Callable, Mapping
from typing import Any, Protocol

from starpulse.contracts.adapters import ChangeRef
from starpulse.pulls.model.pins import Commits
from starpulse.pulls.model.verdicts import Verdicts

__all__ = [
    "Branches",
    "Changes",
    "Commits",
    "Forge",
    "ForgeFields",
    "ForgeReads",
    "ForgeState",
    "Patch",
    "PullMissing",
    "Record",
    "Version",
]

#: A pull request record as the store holds it.
Record = dict[str, Any]
#: What an event, with its fields and time, changes in a record.
Patch = Callable[[Record, Mapping[str, Any], float], Record]
#: What one mergeability answer judges: the head commit and the base tip.
Version = tuple[str, str | None]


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


class ForgeFields(Protocol):
    """The records only a forge adapter shapes and writes, as the projection of the machine events and CI jobs opens,
    patches and reads them."""

    #: What each event changes in those fields, by (machine, event).
    deltas: Mapping[tuple[str, str], Patch]
    #: What an event of a task's phase machines changes in them, by event.
    task_deltas: Mapping[str, Patch]

    def opened(self, repo: str, number: int, body: str, at: float) -> Record:
        """A record for a pull request the events open at `at`."""
        ...

    def current(self, record: Record, at: float) -> Record:
        """`record` with its verdict as its fields read now, ready to be judged at `at`."""
        ...

    def read_at(self, record: Record) -> float:
        """The time of the latest event or delivery the record holds."""
        ...

    def times(self, record: Record) -> Record:
        """The record's read times, which alone moving is no change worth a save."""
        ...

    def stamped(self, read: float, at: float) -> Record:
        """The read times of a record read at `read` and changed by an event of `at`."""
        ...

    def stale(self, record: Record, name: tuple[str, str], at: float) -> bool:
        """Whether the record already holds something newer than the event `name` of `at` says of those fields."""
        ...

    def job(self, fields: Mapping[str, Any]) -> tuple[str, int, Callable[[Record, float], Record | None]] | None:
        """The pull request a CI job ran for, as (repository, number), and what it changes in that record given the time
        of the record's latest event; None when it has nothing to record."""
        ...


class ForgeState(Protocol):
    """The forge's working state behind the task actor's waits, which Pulls reaches only through these: what a stored
    record holds of its checks and mergeability, and when its head was pushed."""

    def head_pushed_at(self, record: Record, time_of: Callable[[str], float | None]) -> float:
        """When the record's head was pushed, by the event that reports the push, whose time `time_of` answers by id;
        a head no event reports takes the adapter's own date of it, 0.0 when it has none."""
        ...

    def version(self, record: Record) -> Version:
        """The head and base tip the record is on."""
        ...

    def mergeability(self, record: Record) -> str:
        """The record's mergeability answer (`MERGEABLE` or `CONFLICTING`), "" while the forge has given none."""
        ...

    def judged(self, record: Record, version: Version) -> str:
        """`mergeability` when the answer was read for `version`, else ""."""
        ...

    def judging(self, record: Record, version: Version) -> bool:
        """Whether the adapter's own read of `version`'s mergeability is coming."""
        ...

    def stale(self, record: Record, version: Version) -> bool:
        """Whether the stored answer was read for another version than `version`."""
        ...

    def answered(self, record: Record, answer: str) -> Record:
        """`record` with `answer` as its mergeability; `UNKNOWN` for none."""
        ...

    def store_answer(self, record: Record, version: Version, answer: str) -> Record | None:
        """`record` to save with `answer` read for `version`, None when it moved since or holds it already."""
        ...

    def moved_head(self, record: Record, head: str, at: float) -> Record:
        """What a head `record` does not hold changes in it, named at `at`."""
        ...

    def checks(self, record: Record) -> tuple[tuple[str, str], ...]:
        """Each required check of the record's head and its result, sorted by name."""
        ...

    def asked(self, record: Record) -> bool:
        """Whether the record says the forge was asked how the pull request stands, and it was open."""
        ...

    def undelivered(self, record: Record) -> bool:
        """Whether no delivery has written the record and it still reads as the events open one."""
        ...

    def read_open(
        self, held: Record | None, repo: str, number: int, found: Verdicts, asked: float
    ) -> tuple[Record | None, bool]:
        """What the forge's answer `found`, asked at `asked`, that the pull request is open leaves to save over `held`
        (None for nothing), and whether it changes what the tasks citing it read."""
        ...


class ForgeReads(Protocol):
    """What a settle or a link write asks of a forge: one pull request as it stands now."""

    def verdicts(self, repo: str, number: int) -> Verdicts:
        """The pull request's verdicts read from the forge now; raises `PullMissing` for one the forge does not know. An end the forge reports (a merge or a close) is also
        posted as its `pull-request` event under the id the forge's own delivery would have had, so a late delivery
        appends nothing."""
        ...
