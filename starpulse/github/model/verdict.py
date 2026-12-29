"""GitHub's pull request record turned into the verdict record Pulls stores and every reader judges.

A record of the adapter holds GitHub's fields and, under `said`, the verdict the machine events projected (None until one
says something)."""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from typing import Any

import _starpulse_pulls

from starpulse.contracts.values.pull_values import CheckResult, CheckState, ChecksVerdict, Conflict
from starpulse.event_log.schema.stamps import iso_utc
from starpulse.pulls.model.verdict import verdict_said
from starpulse.pulls.model.verdicts import Verdicts

__all__ = [
    "CONFLICTS",
    "READ_CHECKS",
    "as_read",
    "bare_detail",
    "checks_verdict",
    "current",
    "judgeable",
    "opened",
    "told",
    "translated",
]

#: GitHub's `mergeable` answer as the verdict's `conflict`.
CONFLICTS = {"MERGEABLE": Conflict.MERGEABLE, "CONFLICTING": Conflict.CONFLICTED}
#: GitHub's answer about a head's required checks (its rollup state) as the verdict's `checks`.
READ_CHECKS: dict[str, ChecksVerdict] = {
    CheckState.PASSED: ChecksVerdict.PASSED,
    CheckState.FAILING: ChecksVerdict.FAILED,
    CheckState.PENDING: ChecksVerdict.PENDING,
}


def checks_verdict(
    state: str, checks: str, head: str, posted: Mapping[str, Any] | None, required: Sequence[Mapping[str, Any]]
) -> str:
    """The one checks status of a pull request: as stored once it is merged or closed; while open, the state of the
    `pr-checks` result `{sha, state}` of its current head (`passed` is `pass`), and `pending` with one of another
    head. That result counts every required check and commit status of that head alone, so a failure of an earlier
    head or of a check not required never moves it, and a required check not yet posted keeps it pending.
    A record no result ever reached (`posted` None) is `failing` if a stored `required` check failed, else `pending`:
    the stored checks never name the base's required set, so only a result says `pass`; a result, even of another head,
    outvotes them."""
    return json.loads(_starpulse_pulls.checks_verdict(state, json.dumps([checks, head, posted, required])))


def translated(record: Mapping[str, Any]) -> dict[str, Any]:
    """The verdict record of GitHub's record: the one its events projected, else the one GitHub's fields seed.
    A merge is final. Short of one, the state and draft flag are GitHub's fields': a delivery that saves a merge, close
    or reopen ahead of its event leaves that event no pull request to apply to, and one that marks it ready publishes no
    event, so the projected verdict never hears of it. No event names a base branch, and one can name a head before a
    `PUSHED` names its branch, so those come from GitHub's fields too."""
    fields = {name: value for name, value in record.items() if name not in ("detail", "verdict")}
    return json.loads(_starpulse_pulls.verdict(record["state"], json.dumps(fields)))


def current(record: Mapping[str, Any]) -> dict[str, Any]:
    """The record with its verdict as its fields read now."""
    return {**record, "verdict": translated(record)}


def judgeable(record: Mapping[str, Any], at: float) -> dict[str, Any]:
    """`current`, with a detail to date a verdict said at `at` in."""
    return current(record) | {"detail": record.get("detail") or bare_detail(at)}


def told(record: Mapping[str, Any], at: float, say: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
    """What `say` changes in the record's verdict at `at` (`verdict_said`), judged off its fields as they read now."""
    return verdict_said(judgeable(record, at), at, say)


def bare_detail(at: float) -> dict[str, Any]:
    """What the Board reads of a record that no read of GitHub made: nothing known of files or the merge commit."""
    stamp = iso_utc(at)
    ci = {"createdAt": stamp, "mergeable": "UNKNOWN", "merged": False, "mergedAt": None}
    return {
        "mergedAt": None,
        "mergeSha": None,
        "files": None,
        "ci": ci | {"commits": {"nodes": []}, "timelineItems": {"nodes": []}},
    }


def opened(repo: str, number: int, body: str, at: float) -> dict[str, Any]:
    """A record for a pull request the events open: draft, no checks, only what the task says of its body."""
    record = {
        "repo": repo,
        "number": number,
        "state": "OPEN",
        "isDraft": True,
        "mergeable": "UNKNOWN",
        "baseRefName": "main",
        "headRefOid": "",
        "body": body,
        "checks": CheckResult.NONE,
        "rollup": None,
        "requiredChecks": [],
        "threads": 0,
        "updatedAt": iso_utc(at),
        "mergedAt": None,
        "mergeSha": None,
        "fetchedAt": at,
        "headRefName": "",
        "unresolvedThreads": None,
        "title": "",
        "said": None,
        "detail": bare_detail(at),
    }
    return current(record)


def as_read(record: dict[str, Any], found: Verdicts, at: float) -> dict[str, Any]:
    """`record` with what GitHub answered of its open pull request, asked at `at`; a field an event has said of it
    since then keeps the event's. The thread list goes with the count, so later deliveries edit what was counted."""
    said = {
        "draft": found.draft,
        "head": found.head_sha,
        "branch": found.head_branch,
        "base": found.base_branch,
        "checks": READ_CHECKS[found.checks],
        "settled": found.settled,
        "unresolved": len(found.threads),
    } | ({} if found.conflict == Conflict.UNKNOWN else {"conflict": found.conflict})
    if not (patch := told(record, at, lambda _current: said)):
        return record
    verdict = patch["verdict"]
    fields = {
        "isDraft": verdict["draft"],
        "headRefOid": verdict["head"],
        "headRefName": verdict["branch"],
        "baseRefName": verdict["base"],
        "threads": verdict["unresolved"],
    }
    if patch["detail"]["verdictAt"]["unresolved"] == at:  # no newer event said the count
        fields["unresolvedThreads"] = [asdict(thread) for thread in found.threads]
    return record | patch | fields | {"fetchedAt": max(at, record["fetchedAt"])}
