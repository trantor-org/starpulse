"""The verdict record: the forge-neutral facts the task actor, the Board and the views judge a pull request on.

It is a closed type: a key outside these fields (a per-check list, a rollup, a required set) is refused, so no forge term
reaches a reader through it. Each field is the fact a machine event of the `pull-request` machine reports.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from starpulse.board.model.rollup import checks_verdict, held_verdict

__all__ = ["CONFLICTS", "Verdict", "card", "full", "seeded", "verdict_of"]


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    state: Literal["open", "closed", "merged"] = "open"
    draft: bool = True
    #: The head commit and its branch, as the last `PUSHED` named them.
    head: str = ""
    branch: str = ""
    checks: Literal["pending", "passed", "failed"] = "pending"
    #: Whether every required check of the head has finished; false for a pending verdict.
    settled: bool = False
    #: Unknown from a new head until the adapter answers for it.
    conflict: Literal["unknown", "mergeable", "conflicted"] = "unknown"
    unresolved: int = 0
    merge_commit: str = ""
    merged_at: str | None = None


_STATES = {"OPEN": "open", "CLOSED": "closed", "MERGED": "merged"}
#: GitHub's `mergeable` answer as the verdict's `conflict`.
CONFLICTS = {"MERGEABLE": "mergeable", "CONFLICTING": "conflicted"}
_CHECKS = {"pass": "passed", "failing": "failed"}


def verdict_of(record: Mapping[str, Any]) -> dict[str, Any]:
    """The verdict record of a pull request record: the one its events projected, else the one its forge fields seed.
    A merge is final. Short of one, the state and draft flag are the forge fields' (`held_verdict`): a delivery that saves a
    merge, close or reopen ahead of its event leaves that event no pull request to apply to, and one that marks it ready
    publishes no event, so the projected verdict never hears of it."""
    if not (verdict := record.get("verdict")):
        return seeded(record)
    if verdict["state"] == "merged":
        return verdict
    ended = {"merged_at": record["mergedAt"], "merge_commit": record["mergeSha"] or ""}
    return held_verdict(verdict, record["state"], record["isDraft"]) | ended


def seeded(record: Mapping[str, Any]) -> dict[str, Any]:
    """The verdict of a record no event has judged yet, from the forge fields the record holds until its readers move:
    its checks are its head's rollup, and a failure is settled once no required check is pending."""
    checks = _CHECKS.get(
        checks_verdict(
            record["state"], record["checks"], record["headRefOid"], record["rollup"], record["requiredChecks"]
        ),
        "pending",
    )
    return Verdict.model_validate(
        {
            "state": _STATES[record["state"]],
            "draft": record["isDraft"],
            "head": record["headRefOid"],
            "branch": record.get("headRefName") or "",
            "checks": checks,
            "settled": checks == "passed"
            or checks == "failed"
            and not any(check["result"] == "pending" for check in record["requiredChecks"]),
            "conflict": CONFLICTS.get(record["mergeable"], "unknown"),
            "unresolved": record["threads"],
            "merge_commit": record["mergeSha"] or "",
            "merged_at": record["mergedAt"],
        }
    ).model_dump()


def card(record: Mapping[str, Any], url: str) -> dict[str, Any]:
    """The fields a pull request's card draws, from the verdict record of `record` (the one `seeded` gives a record no
    event has judged); `url` is its page on its forge."""
    verdict = Verdict.model_validate(verdict_of(record))
    return {
        "repo": record["repo"],
        "number": record["number"],
        "state": verdict.state.upper(),
        "isDraft": verdict.draft,
        "checksVerdict": verdict.checks,
        "checksSettled": verdict.checks != "failed" or verdict.settled,
        "conflictVerdict": verdict.conflict,
        "threads": verdict.unresolved,
        "url": url,
    }


def full(record: Mapping[str, Any], url: str) -> dict[str, Any]:
    """A pull request in full: its `card` plus the head and the merge."""
    verdict = Verdict.model_validate(verdict_of(record))
    return card(record, url) | {
        "headSha": verdict.head,
        "headBranch": verdict.branch,
        "mergeCommit": verdict.merge_commit or None,
        "mergedAt": datetime.fromisoformat(verdict.merged_at).timestamp() if verdict.merged_at else None,
    }
