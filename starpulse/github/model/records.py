"""What GitHub's adapter writes in the forge fields of a pull request's record, shared by its readers."""

from typing import Any

from starpulse.contracts.values.pull_values import CheckResult, CheckState
from starpulse.github.model.verdict import bare_detail

__all__ = ["REPORT_RESULTS", "new_head", "unjudged"]

#: A reported check state as the required check's stored result.
REPORT_RESULTS: dict[str, CheckResult] = {
    CheckState.PASSED: CheckResult.PASS,
    CheckState.FAILING: CheckResult.FAILING,
    CheckState.PENDING: CheckResult.PENDING,
}


def unjudged(record: dict[str, Any]) -> dict[str, Any]:
    """What a new head does to the stored mergeability: a verdict of the head the record names (a conflict before a
    rebase push) says nothing of the new one. A record with no head (a `PUSHED` cleared it) keeps its verdict: the
    pre-push hook judged the new head after that push."""
    return {"mergeable": "UNKNOWN"} if record["headRefOid"] else {}


def new_head(record: dict[str, Any], sha: str, at: float) -> dict[str, Any]:
    """What a head `record` does not hold changes in it: the head, when it was named, and verdicts read anew."""
    # `headAt` is when the new head was named: a push's `PUSHED` from before it, projected after it, leaves it alone
    named = {"headRefOid": sha, "detail": (record["detail"] or bare_detail(at)) | {"headAt": at}}
    forgotten = [
        {"name": check["name"], "result": CheckResult.PENDING} for check in record["requiredChecks"]
    ]  # the old head's verdicts
    return named | {"requiredChecks": forgotten} | unjudged(record)
