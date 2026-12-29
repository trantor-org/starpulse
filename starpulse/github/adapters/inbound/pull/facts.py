"""What the saved deliveries other than `pull_request` say of a pull request's record: required-check results, review
threads, the CI trail and force pushes.

A delivery that names a head SHA (`check_run`, `status`, `check_suite`, `workflow_run`) writes each open record whose
head it is. A required check is one the record names, or one the kept required set (`Kept`) names while the
record does not list it yet; a result for any other check is not the record's. A delivery whose pull request the store
lacks writes nothing: the reconcile brings that record in whole.
"""

from collections.abc import Callable, Mapping
from typing import Any

from starpulse.contracts.values.pull_values import CheckResult, CheckState
from starpulse.event_log.schema.stamps import iso_utc
from starpulse.github.model.delivery import Delivery
from starpulse.github.model.required import rollup_state, with_missing
from starpulse.github.model.verdict import bare_detail, told
from starpulse.pulls.ports.forge import Record
from starpulse.pulls.ports.stored_pulls import AmendedPulls

__all__ = ["FACTS", "Handler", "Kept", "forced_push", "pushed_branch", "unkept"]

#: The contexts required of a pull request by its `(repository, base, head branch)`: the ones the pull reads keep for
#: the base (`PullReads.required`) and the head branch's own, empty when none is kept.
Kept = Callable[[str, str, str], frozenset[str]]
Handler = Callable[[AmendedPulls, Delivery, Mapping[str, Any], float, Kept], bool]
Edit = Callable[[Record, float], Record]


def unkept(_repository: str, _base: str, _head_ref: str) -> frozenset[str]:
    return frozenset()


_PASSED = frozenset({"success", "neutral", "skipped"})
_STATUS_RESULTS = {"success": CheckResult.PASS, "pending": CheckResult.PENDING}  # any other state fails


def _write(store: AmendedPulls, records: list[Record], edit: Edit, now: float, head: str | None = None) -> bool:
    def change(current: Record | None) -> Record | None:
        if not current or (head is not None and current["headRefOid"] != head):  # a push moved the head since the read
            return None
        delta = edit(current, now)
        return current | delta if delta else None

    return any([store.amend(record["repo"], record["number"], change) for record in records])


def _at_head(store: AmendedPulls, repo: str, sha: str) -> list[Record]:
    return [record for record in store.find(repo, state="OPEN") if sha and record["headRefOid"] == sha]


def _posted(name: str, result: str, kept: Kept) -> Edit:
    def edit(record: Record, now: float) -> Record:
        checks = record["requiredChecks"]
        listed = {check["name"] for check in checks}
        if (
            name not in listed
        ):  # a result posted before any read listed the head's checks is kept when the base requires it
            required = kept(record["repo"], record["baseRefName"], record["headRefName"] or "")
            if name not in required:
                return {}
            checks = sorted(with_missing(checks, listed, sorted(required)), key=lambda check: check["name"])
        posted = [{**check, "result": result, "at": now} if check["name"] == name else check for check in checks]
        changed = {"requiredChecks": posted, "fetchedAt": max(now, record["fetchedAt"])}
        rollup = {"sha": record["headRefOid"], "state": rollup_state(posted), "at": now}
        if result == CheckResult.PASS:  # a pass is the head rollup's to say (`HeadChecks`, `settle_checks`)
            held = record["rollup"] or {}
            held_now = (held.get("sha"), held.get("state"), rollup["state"])
            if held_now != (rollup["sha"], CheckState.FAILING, CheckState.PENDING):
                return changed
            rollup["at"] = held["at"]  # clears the failure, dated no later, so a pass planned earlier still applies
        return changed | {"rollup": rollup}

    return edit


def _check_run(store: AmendedPulls, delivery: Delivery, payload: Mapping[str, Any], now: float, kept: Kept) -> bool:
    run = payload["check_run"]
    if delivery.action not in {"created", "completed"} or not run.get(
        "conclusion"
    ):  # created already completed arrives as `created`; a rerequest repeats an old conclusion
        return False
    result = CheckResult.PASS if run["conclusion"] in _PASSED else CheckResult.FAILING
    return _write(
        store,
        _at_head(store, delivery.repository, run["head_sha"]),
        _posted(run["name"], result, kept),
        now,
        run["head_sha"],
    )


def _status(store: AmendedPulls, delivery: Delivery, payload: Mapping[str, Any], now: float, kept: Kept) -> bool:
    result = _STATUS_RESULTS.get(payload["state"], CheckResult.FAILING)
    return _write(
        store,
        _at_head(store, delivery.repository, payload["sha"]),
        _posted(payload["context"], result, kept),
        now,
        payload["sha"],
    )


def _with_suite(ci: Mapping[str, Any], sha: str, suite_id: int, fields: Record) -> Record:
    """`ci` with suite `suite_id` of commit `sha` changed by `fields`, made first when unknown; the commit joins the
    chain at its end when the trail lacks it."""
    commits = list(ci["commits"]["nodes"])
    at = next((i for i, node in enumerate(commits) if node["commit"]["oid"] == sha), len(commits))
    commit = commits[at]["commit"] if at < len(commits) else {"oid": sha, "checkSuites": {"nodes": []}}
    suites = commit["checkSuites"]["nodes"]
    known = next((suite for suite in suites if suite.get("id") == suite_id), {})
    suite = {"id": suite_id} | known | fields
    node = {"commit": commit | {"checkSuites": {"nodes": [s for s in suites if s is not known] + [suite]}}}
    return dict(ci) | {"commits": {"nodes": [*commits[:at], node, *commits[at + 1 :]]}}


def _suite(sha: str, suite_id: int, fields: Record) -> Edit:
    def edit(record: Record, now: float) -> Record:
        detail = record["detail"] or bare_detail(now)
        return {"detail": detail | {"ci": _with_suite(detail["ci"], sha, suite_id, fields)}}

    return edit


def _upper(value: str | None) -> str | None:
    return value.upper() if value else None


def _stamped(run: Mapping[str, Any]) -> Record:
    return {
        "status": _upper(run["status"]),
        "conclusion": _upper(run["conclusion"]),
        "createdAt": run["created_at"],
        "updatedAt": run["updated_at"],
    }


def _check_suite(store: AmendedPulls, delivery: Delivery, payload: Mapping[str, Any], now: float, _kept: Kept) -> bool:
    if delivery.action != "completed":
        return False
    suite = payload["check_suite"]
    if "head_sha" not in suite:  # a reconcile row queued before its body carried the head
        return False
    edit = _suite(suite["head_sha"], suite["id"], _stamped(suite))
    return _write(store, _at_head(store, delivery.repository, suite["head_sha"]), edit, now, suite["head_sha"])


def _workflow_run(store: AmendedPulls, delivery: Delivery, payload: Mapping[str, Any], now: float, _kept: Kept) -> bool:
    run = payload["workflow_run"]
    edit = _suite(
        run["head_sha"], run["check_suite_id"], _stamped(run) | {"workflowRun": {"runAttempt": run["run_attempt"]}}
    )
    return _write(store, _at_head(store, delivery.repository, run["head_sha"]), edit, now, run["head_sha"])


def _forced(sha: str, at: float) -> Edit:
    def edit(record: Record, now: float) -> Record:
        detail = record["detail"] or bare_detail(now)
        items = detail["ci"]["timelineItems"]["nodes"]
        if any(item["afterCommit"]["oid"] == sha for item in items):
            return {}
        item = {"createdAt": iso_utc(at), "afterCommit": {"oid": sha}}
        return {"detail": detail | {"ci": detail["ci"] | {"timelineItems": {"nodes": [*items, item]}}}}

    return edit


def pushed_branch(store: AmendedPulls, delivery: Delivery, payload: Mapping[str, Any]) -> list[Record]:
    """The open records headed by the branch the push `payload` wrote."""
    branch = str(payload.get("ref")).removeprefix("refs/heads/")
    return [pull for pull in store.find(delivery.repository, state="OPEN") if pull["headRefName"] == branch]


def forced_push(store: AmendedPulls, delivery: Delivery, payload: Mapping[str, Any], now: float) -> bool:
    """Add the force push `payload` of a pull request's head branch to its CI trail."""
    pushed = payload["repository"].get("pushed_at")
    at = float(pushed) if isinstance(pushed, int | float) else now
    headed = pushed_branch(store, delivery, payload)
    return _write(store, headed, _forced(payload["after"], at), now)


def _thread_edit(change: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]) -> Edit:
    def edit(record: Record, now: float) -> Record:
        held = record["unresolvedThreads"] or []
        threads = change(list(held))
        if [thread["id"] for thread in threads] == [thread["id"] for thread in held]:
            return {}
        counted = {"threads": len(threads), "unresolvedThreads": threads}
        if not record.get("said"):  # its verdict is read off the count above
            return counted
        # no event follows a resolve, so a record the events have judged is told the count here
        return counted | told(record | counted, now, lambda _: {"unresolved": len(threads)})

    return edit


def _opens(comment: Mapping[str, Any]) -> Edit:
    thread = {
        "id": str(comment["id"]),
        "author": (comment.get("user") or {}).get("login"),
    }  # keyed by its first comment
    return _thread_edit(
        lambda threads: threads if any(t["id"] == thread["id"] for t in threads) else [*threads, thread]
    )


def _resolves(comment: Mapping[str, Any]) -> Edit:
    return _thread_edit(lambda threads: [thread for thread in threads if thread["id"] != str(comment["id"])])


def _in_pull(store: AmendedPulls, delivery: Delivery, payload: Mapping[str, Any]) -> list[Record]:
    return store.find(delivery.repository, payload["pull_request"]["number"])


def _review_comment(
    store: AmendedPulls, delivery: Delivery, payload: Mapping[str, Any], now: float, _kept: Kept
) -> bool:
    comment = payload["comment"]
    if delivery.action != "created" or comment.get(
        "in_reply_to_id"
    ):  # a reply joins a thread an earlier comment opened
        return False
    return _write(store, _in_pull(store, delivery, payload), _opens(comment), now)


def _review_thread(
    store: AmendedPulls, delivery: Delivery, payload: Mapping[str, Any], now: float, _kept: Kept
) -> bool:
    first = payload["thread"]["comments"][0]
    edits = {"resolved": _resolves(first), "unresolved": _opens(first)}
    return delivery.action in edits and _write(store, _in_pull(store, delivery, payload), edits[delivery.action], now)


FACTS: dict[str, Handler] = {
    "check_run": _check_run,
    "status": _status,
    "check_suite": _check_suite,
    "workflow_run": _workflow_run,
    "pull_request_review_comment": _review_comment,
    "pull_request_review_thread": _review_thread,
}
