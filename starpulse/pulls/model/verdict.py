"""The verdict record: the forge-neutral facts the task actor, the Board and the views judge a pull request on.

It is a closed type: a key outside these fields (a per-check list, a rollup, a required set) is refused, so no forge term
reaches a reader through it. Each field is the fact a machine event of the `pull-request` machine reports.
"""

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from starpulse.board.model.rollup import checks_verdict, held_verdict
from starpulse.contracts.stamps import iso_utc

__all__ = ["CONFLICTS", "READ_CHECKS", "Verdict", "bare_detail", "card", "full", "seeded", "verdict_of", "verdict_said"]


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    state: Literal["open", "closed", "merged"] = "open"
    draft: bool = True
    #: The head commit and its branch, as the last `PUSHED` named them.
    head: str = ""
    branch: str = ""
    #: The branch it merges into.
    base: str = ""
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
#: A forge's answer about a head's required checks (its rollup state) as the verdict's `checks`.
READ_CHECKS = {"passed": "passed", "failing": "failed", "pending": "pending"}


def verdict_of(record: Mapping[str, Any]) -> dict[str, Any]:
    """The verdict record of a pull request record: the one its events projected, else the one its forge fields seed.
    A merge is final. Short of one, the state and draft flag are the forge fields' (`held_verdict`): a delivery that saves a
    merge, close or reopen ahead of its event leaves that event no pull request to apply to, and one that marks it ready
    publishes no event, so the projected verdict never hears of it. No event names a base branch, and one can name a
    head before a `PUSHED` names its branch, so those come from the forge fields too."""
    if not (verdict := record.get("verdict")):
        return seeded(record)
    branches = {"base": record["baseRefName"], "branch": verdict["branch"] or record.get("headRefName") or ""}
    if verdict["state"] == "merged":
        return verdict | branches
    ended = {"merged_at": record["mergedAt"], "merge_commit": record["mergeSha"] or ""}
    return held_verdict(verdict, record["state"], record["isDraft"]) | ended | branches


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
            "base": record["baseRefName"],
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


def bare_detail(at: float) -> dict[str, Any]:
    """What the Board reads of a record that no read of GitHub made: nothing known of files or the merge commit."""
    stamp = iso_utc(at)
    ci = {"createdAt": stamp, "mergeable": "UNKNOWN", "merged": False, "mergedAt": None}
    return {
        "mergedAt": None,
        "mergeSha": None,
        "behindMain": None,
        "files": None,
        "ci": ci | {"commits": {"nodes": []}, "timelineItems": {"nodes": []}},
    }


def verdict_said(
    record: Mapping[str, Any], at: float, say: Callable[[dict[str, Any]], dict[str, Any]]
) -> dict[str, Any]:
    """The record's new verdict when what `say` says of it at `at` is news, else nothing. Each field keeps its own time,
    so one older than the last that said something of it is already in it, as a replay of the log is."""
    detail = record.get("detail") or bare_detail(at)
    held = detail.get("verdictAt") or {}
    # one time per field, so an event of one never discards the newer say of another; a record kept with one time for all fields has it for each
    times = held if isinstance(held, Mapping) else dict.fromkeys(Verdict.model_fields, held)
    current = verdict_of(record)
    said = {field: value for field, value in say(current).items() if at >= times.get(field, 0)}
    merged = Verdict.model_validate(current | said).model_dump()
    stamped = times | dict.fromkeys(
        said, at
    )  # an answer of the value held still dates the field, so an older one cannot replace it
    if merged == record.get("verdict") and stamped == times:
        return {}
    return {"verdict": merged, "detail": detail | {"verdictAt": stamped}}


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
