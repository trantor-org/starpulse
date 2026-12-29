"""GitHub's record of a pull request, as the machine events and CI jobs open and change it: its state, draft flag, head,
threads, per-check results, rollup, required set, mergeability and CI trail. `RecordProjection` asks `GitHubFields` for
all of it and itself says only what each event means for the verdict.

A completed job of `ci:jobs` names the pull request it ran for, so it needs no task: it sets the head commit the job
validated and its check's result on a record the store already holds. The same job also arrives as an event of the
`ci-job` machine on `machine:events`, its pull request, head commit and job in `data`; both are read until the
`ci:jobs` stream is dropped. A head's rollup (`ROLLUP_*` of the `pr-checks` machine) is stored as `{sha, state}`: the
board reads a pull request as checks passed only when the rollup of its current head says so.
"""

from collections.abc import Callable, Mapping
from typing import Any

from starpulse.contracts.values.pull_values import CheckResult, CheckState
from starpulse.contracts.values.store_values import RunStatus
from starpulse.event_log.schema.stamps import iso_utc
from starpulse.github.model.records import REPORT_RESULTS, unjudged
from starpulse.github.model.verdict import bare_detail, judgeable, opened
from starpulse.pulls.ports.forge import Patch, Record

__all__ = ["GitHubFields", "reopened"]

PULL_MACHINE = "pull-request"
JOB_MACHINE = "ci-job"
CHECKS_MACHINE = "pr-checks"
# A canceled or unknown job says nothing of its check.
JOB_RESULTS = {RunStatus.SUCCEEDED: CheckResult.PASS, RunStatus.FAILED: CheckResult.FAILING}
# A `ci-job` event as the result `ci:jobs` names.
JOB_EVENTS = {"JOB_SUCCEEDED": RunStatus.SUCCEEDED, "JOB_FAILED": RunStatus.FAILED}
ROLLUPS = {(CHECKS_MACHINE, f"ROLLUP_{state}") for state in ("PASSED", "FAILING", "PENDING")}
REPORTED = (CHECKS_MACHINE, "CHECK_REPORTED")


def _closed(state: str) -> Patch:
    def delta(record: Record, _fields: Mapping[str, Any], at: float) -> Record:
        stamp = iso_utc(at) if state == "MERGED" else None
        detail = record["detail"] or bare_detail(at)
        closed = {"closed": state == "CLOSED", "closedAt": None if stamp else iso_utc(at)}
        ci = detail["ci"] | {"merged": state == "MERGED", "mergedAt": stamp} | closed
        return {"state": state, "mergedAt": stamp, "detail": detail | {"mergedAt": stamp, "ci": ci}}

    return delta


def reopened(record: Record, _fields: Mapping[str, Any], at: float) -> Record:
    """An open record again, its CI detail no longer closed."""
    detail = record["detail"] or bare_detail(at)
    return {"state": "OPEN", "detail": detail | {"ci": detail["ci"] | {"closed": False, "closedAt": None}}}


def _rollup(record: Record, fields: Mapping[str, Any], at: float) -> Record:
    data = fields["data"]
    failed = {"check": str(data["check"]), "failed_at": data.get("at")} if data.get("check") else {}
    return {
        "rollup": {"sha": str(data["sha"]), "state": str(data["state"]), "at": at} | failed
    }  # the store derives `checks` from it; a refailing check is kept for the consumer to tell a repeat of it


def _reported(record: Record, fields: Mapping[str, Any], at: float) -> Record:
    data = fields["data"]
    if not (
        data.get("required")
        and data.get("sha") == record["headRefOid"]
        and (data.get("repository"), data.get("pr")) == (record["repo"], record["number"])
    ):
        return {}
    result = REPORT_RESULTS.get(str(data.get("state")))
    checks = [check for check in record["requiredChecks"] if check["name"] != data["name"]]
    return (
        {
            "requiredChecks": sorted(
                [*checks, {"name": str(data["name"]), "result": result, "at": at}], key=lambda check: check["name"]
            )
        }
        if result
        else {}
    )


def _mergeability(value: str) -> Patch:
    def delta(record: Record, fields: Mapping[str, Any], _at: float) -> Record:
        data = fields.get("data")
        sha = data.get("sha") if isinstance(data, Mapping) else None
        # a result of another head than the record's (a sibling task's push) says nothing of this head
        return {} if sha and record["headRefOid"] and sha != record["headRefOid"] else {"mergeable": value}

    return delta


def _threads(_record: Record, fields: Mapping[str, Any], _at: float) -> Record:
    count = int(fields["unresolved"])
    return {"threads": count} | ({"unresolvedThreads": []} if count == 0 else {})


def _pushed(record: Record, fields: Mapping[str, Any], at: float) -> Record:
    data = fields.get("data")
    if isinstance(data, Mapping) and data.get("sha") and data["sha"] == record["headRefOid"]:
        return {}  # a push of the head the record holds replaced nothing, and no later check event would name it again
    # no head: `checks` pending until the delivery names the new one; the rollup forgets the replaced head's
    # verdict, so a read of that head begun before the push and saved after it
    # never reads green again
    return {
        "headRefOid": "",
        "detail": (record.get("detail") or bare_detail(at)) | {"headAt": at},  # a check can name the head first
        "requiredChecks": [],
        "mergeable": "UNKNOWN",
        "rollup": {"sha": "", "state": CheckState.PENDING, "at": at},
    }


class GitHubFields:
    """GitHub's `ForgeFields`."""

    deltas: Mapping[tuple[str, str], Patch] = {
        (PULL_MACHINE, "PR_OPENED"): lambda *_: {"state": "OPEN"},
        (PULL_MACHINE, "PR_REOPENED"): reopened,
        (PULL_MACHINE, "PR_DRAFTED"): lambda *_: {"isDraft": True},
        (PULL_MACHINE, "THREADS_CHANGED"): _threads,
        (PULL_MACHINE, "CONFLICTED"): _mergeability("CONFLICTING"),
        (PULL_MACHINE, "MERGEABLE"): _mergeability("MERGEABLE"),
        (PULL_MACHINE, "PR_MERGED"): _closed("MERGED"),
        (PULL_MACHINE, "PR_CLOSED"): _closed("CLOSED"),
        REPORTED: _reported,
    } | dict.fromkeys(ROLLUPS, _rollup)
    task_deltas: Mapping[str, Patch] = {"PR_READY": lambda *_: {"isDraft": False}, "PUSHED": _pushed}

    def opened(self, repo: str, number: int, body: str, at: float) -> Record:
        return opened(repo, number, body, at)

    def current(self, record: Record, at: float) -> Record:
        return judgeable(record, at)

    def read_at(self, record: Record) -> float:
        return record["fetchedAt"]

    def times(self, record: Record) -> Record:
        return {name: record[name] for name in ("fetchedAt", "updatedAt")}

    def stamped(self, read: float, at: float) -> Record:
        return {"fetchedAt": read, "updatedAt": iso_utc(at)}

    def stale(self, record: Record, name: tuple[str, str], at: float) -> bool:
        if (
            name in ROLLUPS
        ):  # an older rollup, of a head the pull request has since left, must not replace the newer one
            return at < ((record.get("rollup") or {}).get("at") or 0)
        # a delivery applied after a task's push already named the head it made
        return name[1] == "PUSHED" and name[0] != PULL_MACHINE and at < ((record["detail"] or {}).get("headAt") or 0)

    def job(self, fields: Mapping[str, Any]) -> tuple[str, int, Callable[[Record, float], Record | None]] | None:
        """A `ci:jobs` entry, or a `ci-job` event as the entry it stands for. A job of another head than the record's
        replaces the head and its checks only if it is no older than the record: a replayed job of an earlier head must
        not take them back."""
        if fields.get("machine") == JOB_MACHINE:
            data, outcome = fields.get("data"), JOB_EVENTS.get(str(fields.get("event")))
            if not (isinstance(data, Mapping) and outcome):
                return None
            entry: dict[str, Any] = dict(data)
            entry["result"], entry["time"] = outcome, fields.get("time")
            fields = entry
        result = JOB_RESULTS.get(str(fields.get("result")))
        try:
            repo, number, at = str(fields["repository"]), int(fields["pr"]), float(fields["time"])
            head, job = str(fields["head_sha"]), str(fields["job"])
        except KeyError, TypeError, ValueError:
            return None
        if not result:
            return None

        def change(record: Record, read: float) -> Record | None:
            if head != record["headRefOid"]:
                if at < read:
                    return None
                checks, moved = [], unjudged(record)
            elif any(check["name"] == job and at < check.get("at", 0) for check in record["requiredChecks"]):
                return None  # an earlier run of this check, published after a later one
            else:
                checks, moved = [check for check in record["requiredChecks"] if check["name"] != job], {}
            checks = sorted([*checks, {"name": job, "result": result, "at": at}], key=lambda check: check["name"])
            return moved | {"headRefOid": head, "requiredChecks": checks, "fetchedAt": max(at, read)}

        return repo, number, change
