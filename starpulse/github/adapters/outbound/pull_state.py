"""What a stored record holds of GitHub's checks and mergeability, which the task actor's waits read and write only
through here (`ForgeState`)."""

from starpulse.github.model.records import new_head
from starpulse.pulls.model.verdict import verdict_said
from starpulse.pulls.ports.forge import Record, Version

__all__ = ["GitHubState"]

#: The `mergeable` answers that settle a pull request; any other value is GitHub still computing.
_JUDGED = ("MERGEABLE", "CONFLICTING")


class GitHubState:
    """GitHub's `ForgeState`. A version's base tip is `mergeBase`, which a push that changed none of the pull request's
    files leaves behind `baseOid`; `mergeableAt` is the version the stored answer judged, and `judgingAt` the one a base
    push's read is about to."""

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
        return {**record, "mergeable": answer}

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

    def moved_head(self, record: Record, head: str, at: float) -> Record:
        """No `PUSHED` follows a head found this way, so a record's verdict moves to it here, with nothing judged."""
        moved = new_head(record, head, at)
        if not record.get("verdict"):  # its verdict is read off the fields above
            return moved
        unjudged = {"head": head, "checks": "pending", "settled": False, "conflict": "unknown"}
        return moved | verdict_said(record | moved, at, lambda _: unjudged)

    def checks(self, record: Record) -> tuple[tuple[str, str], ...]:
        return tuple(sorted((check["name"], check["result"]) for check in record.get("requiredChecks") or ()))

    def asked(self, record: Record) -> bool:
        return bool((record.get("detail") or {}).get("endRead"))

    def mark_asked(self, record: Record) -> Record | None:
        detail = record.get("detail")
        return record | {"detail": detail | {"endRead": True}} if detail else None

    def undelivered(self, record: Record) -> bool:
        return not (record.get("detail") or {}).get("deliveredAt") and (record["isDraft"] or not record["headRefOid"])
