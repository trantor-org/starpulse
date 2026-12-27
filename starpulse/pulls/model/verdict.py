"""The verdict record: the forge-neutral facts the task actor, the Board and the views judge a pull request on.

It is a closed type: a key outside these fields (a per-check list, a required set) is refused, so no forge term
reaches a reader through it. Each field is the fact a machine event of the `pull-request` machine reports.
"""

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

__all__ = ["Verdict", "card", "full", "verdict_said"]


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
    #: A draft head's verdict, apart from `checks` so no gate reads it once the pull request is ready.
    draft_checks: Literal["pending", "passed", "failed"] = "pending"
    #: Unknown from a new head until the adapter answers for it.
    conflict: Literal["unknown", "mergeable", "conflicted"] = "unknown"
    unresolved: int = 0
    merge_commit: str = ""
    merged_at: str | None = None
    #: Whether a bot merged it; None while nothing named who did.
    merged_by_bot: bool | None = None


def verdict_said(
    record: Mapping[str, Any], at: float, say: Callable[[dict[str, Any]], dict[str, Any]]
) -> dict[str, Any]:
    """The record's new verdict when what `say` says of it at `at` is news, else nothing. `said` is the verdict the events
    have projected so far; the record's `verdict` is what it reads now. Each field keeps its own time,
    so one older than the last that said something of it is already in it, as a replay of the log is."""
    detail = record.get("detail") or {}
    held = detail.get("verdictAt") or {}
    # one time per field, so an event of one never discards the newer say of another; a record kept with one time for all fields has it for each
    times = held if isinstance(held, Mapping) else dict.fromkeys(Verdict.model_fields, held)
    current = record["verdict"]
    said = {field: value for field, value in say(current).items() if at >= times.get(field, 0)}
    judged = Verdict.model_validate(current | said)
    merged = judged.model_dump(exclude={"merged_by_bot"} if judged.merged_by_bot is None else None)
    stamped = times | dict.fromkeys(
        said, at
    )  # an answer of the value held still dates the field, so an older one cannot replace it
    if merged == record.get("said") and stamped == times:
        return {}
    return {"said": merged, "verdict": merged, "detail": detail | {"verdictAt": stamped}}


def card(record: Mapping[str, Any], url: str) -> dict[str, Any]:
    """The fields a pull request's card draws, from the verdict record of `record`; `url` is its page on its forge."""
    verdict = Verdict.model_validate(record["verdict"])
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
        "delivered": None,
        "mergeSha": verdict.merge_commit or None,
        "mergedOn": verdict.merged_at or None,
    }


def full(record: Mapping[str, Any], url: str) -> dict[str, Any]:
    """A pull request in full: its `card` plus the head and the merge."""
    verdict = Verdict.model_validate(record["verdict"])
    return card(record, url) | {
        "headSha": verdict.head,
        "headBranch": verdict.branch,
        "mergeCommit": verdict.merge_commit or None,
        "mergedAt": datetime.fromisoformat(verdict.merged_at).timestamp() if verdict.merged_at else None,
    }
