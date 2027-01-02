"""What a stored record holds of GitHub's checks and mergeability, which the task actor's waits read and write only
through here (`ForgeState`)."""

import logging
from collections.abc import Callable

from starpulse.contracts.values.pull_values import ChecksVerdict, Conflict
from starpulse.event_log.schema.stamps import epoch_of
from starpulse.github.adapters.outbound.pull.reads import PullReads, read_files
from starpulse.github.model.events import Fact, event_id
from starpulse.github.model.records import new_head
from starpulse.github.model.verdict import as_read, current, opened, told
from starpulse.pulls.model.verdicts import Verdicts
from starpulse.pulls.ports.forge import Record, Version
from starpulse.pulls.ports.stored_pulls import AmendedPulls

__all__ = ["GitHubState"]

logger = logging.getLogger(__name__)

#: The `mergeable` answers that settle a pull request; any other value is GitHub still computing.
_JUDGED = ("MERGEABLE", "CONFLICTING")


class GitHubState:
    """GitHub's `ForgeState`. A version's base tip is `mergeBase`, which a push that changed none of the pull request's
    files leaves behind `baseOid`; `mergeableAt` is the version the stored answer judged, and `judgingAt` the one a base
    push's read is about to. With `reads`, a file listing the record does not hold is read when asked for, while open."""

    def __init__(self, pulls: AmendedPulls | None = None, reads: PullReads | None = None) -> None:
        self._pulls, self._reads = pulls, reads

    def _kept(self, repo: str, number: int) -> Record:
        """The stored record with its `detail`, empty with none."""
        kept = self._pulls.find(repo=repo, number=number, detailed=True) if self._pulls else []
        return kept[0] if kept else {}

    @staticmethod
    def _listed(kept: Record, head: str) -> bool:
        """Whether the record holds the forge's listing for `head` against its base, one cut short too."""
        return (kept.get("detail") or {}).get("filesAt") == [head, kept.get("baseRefName")]

    def head_pushed_at(self, record: Record, time_of: Callable[[str], float | None]) -> float:
        """The time of the head's `PUSHED`. A head none reports (GitHub's opening of or push to a pull request no task
        links yet, one a read found) takes the later of `headAt` and the pull request's `createdAt` in `pulls`."""
        repo, number = record["repo"], record["number"]
        if at := time_of(event_id(Fact("PUSHED", repo, number, record["verdict"]["head"]))):
            return at
        detail = self._kept(repo, number).get("detail") or {}
        opened = (detail.get("ci") or {}).get("createdAt")
        return max(detail.get("headAt") or 0.0, epoch_of(opened) if opened else 0.0)

    def version(self, record: Record) -> Version:
        detail = record.get("detail") or {}
        return record.get("headRefOid", ""), detail.get("mergeBase") or detail.get("baseOid")

    def mergeability(self, record: Record) -> str:
        return record["mergeable"] if record["mergeable"] in _JUDGED else ""

    def judged(self, record: Record, version: Version) -> str:
        at = (record.get("detail") or {}).get("mergeableAt")
        return self.mergeability(record) if at == list(version) else ""

    def judging(self, record: Record, version: Version) -> bool:
        return (record.get("detail") or {}).get("judgingAt") == list(version)

    def stale(self, record: Record, version: Version) -> bool:
        return (record.get("detail") or {}).get("mergeableAt") not in (None, list(version))

    def answered(self, record: Record, answer: str) -> Record:
        return current({**record, "mergeable": answer})

    def store_answer(self, record: Record, version: Version, answer: str) -> Record | None:
        detail = record.get("detail") or {}
        if self.version(record) != version or (record["mergeable"], detail.get("mergeableAt")) == (
            answer,
            list(version),
        ):
            return None
        judged = (
            {"detail": detail | {"mergeableAt": list(version)}} if detail else {}
        )  # a bare record gains no partial detail
        return record | {"mergeable": answer} | judged

    def changed_paths(self, record: Record) -> list[str] | None:
        repo, number, head = record["repo"], record["number"], record["verdict"]["head"]
        kept = self._kept(repo, number)
        # a pull request that is over has nothing to merge, and a replay of its history would list each one
        if (
            not self._listed(kept, head)
            and self._pulls
            and self._reads
            and (kept.get("state"), kept.get("headRefOid")) == ("OPEN", head)
        ):
            try:
                read_files(self._pulls, self._reads, repo, number)
            except Exception:  # unread paths match no rule, so the pull request waits for the operator
                logger.exception("cannot read the files %s#%s changes", repo, number)
            kept = self._kept(repo, number)
        detail = kept.get("detail") or {}
        files = detail.get("files")
        if files is None or not self._listed(kept, head):
            return None
        return [*files, *detail.get("renamedFrom", ())]

    def moved_head(self, record: Record, head: str, at: float) -> Record:
        """No `PUSHED` follows a head found this way, so a record's verdict moves to it here, with nothing judged."""
        moved = new_head(record, head, at)
        if not record.get("said"):  # its verdict is read off the fields above
            return moved
        unjudged = {"head": head, "checks": ChecksVerdict.PENDING, "settled": False, "conflict": Conflict.UNKNOWN}
        return moved | told(record | moved, at, lambda _: unjudged)

    def checks(self, record: Record) -> tuple[tuple[str, str], ...]:
        return tuple(sorted((check["name"], check["result"]) for check in record.get("requiredChecks") or ()))

    def asked(self, record: Record) -> bool:
        return bool((record.get("detail") or {}).get("endRead"))

    def undelivered(self, record: Record) -> bool:
        return not (record.get("detail") or {}).get("deliveredAt") and (record["isDraft"] or not record["headRefOid"])

    def read_open(
        self, held: Record | None, repo: str, number: int, found: Verdicts, asked: float
    ) -> tuple[Record | None, bool]:
        record = held or opened(repo, number, "", asked)
        if record["state"] != "OPEN":
            return None, False
        if self.undelivered(record):
            record = as_read(record, found, asked)
        untimed = {"fetchedAt": None, "detail": None}  # a repeated answer moves only these
        moved = held is None or record | untimed != held | untimed
        detail = record.get("detail")  # one with none has no place to say the forge was asked
        stored = record | {"detail": detail | {"endRead": True}} if detail else None
        return (None if stored == held else stored), moved
