"""Check deliveries as per-check reports, and a head's rollup against the base ruleset's required checks.

A report is one check's state on one commit: `passed`, `failing` or `pending`. A rollup reads every required check of
the base branch's rules on the current head: a required check that has posted nothing is `pending`, never green.
"""

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from starpulse.contracts.values.pull_values import CheckState

__all__ = [
    "FAILED",
    "PASSED",
    "HeadRequired",
    "Report",
    "dict_of",
    "no_head_checks",
    "report_of",
    "required_of",
    "results_of",
    "rollup",
]

#: The checks required of a pull request by its `(repository, head branch)`, beside what its base's rules require.
HeadRequired = Callable[[str, str], frozenset[str]]

#: The conclusions of a completed check run that count as a pass, and as a failure; any other leaves it pending.
PASSED = frozenset({"success", "neutral", "skipped"})
FAILED = frozenset({"failure", "timed_out", "cancelled", "action_required", "startup_failure", "stale"})
_STATUS = {
    "success": CheckState.PASSED,
    "pending": CheckState.PENDING,
    "failure": CheckState.FAILING,
    "error": CheckState.FAILING,
}
_WORST = (CheckState.FAILING, CheckState.PENDING, CheckState.PASSED)
#: A line a tool wrote about one fault: a lint code, a failed test, an exception or an `error:`.
_ERROR_LINE = re.compile(r"\b[A-Z]{1,4}\d{3,4}\b|^(?:E|FAILED)\s|\w(?:Error|Exception):|\b(?i:error|fatal):")


@dataclass(frozen=True)
class Report:
    """One check's `state` on commit `sha`; `key` names the delivery's record and state, so a redelivery repeats it."""

    repository: str
    sha: str
    name: str
    state: str
    key: str
    pulls: tuple[int, ...] = ()
    at: str = ""
    """GitHub's own timestamp of this state, ISO 8601 UTC, empty when the delivery carries none."""
    listed: bool = False
    """Whether `pulls` is GitHub's list of the open pull requests of the head's branch (a branch check run or suite), so
    an empty one names none from this repository."""
    cancelled: bool = False
    """Whether CI stopped the check instead of judging it: it reads `failing`, yet is no new failure of a head that has
    already named one."""
    text: str = ""
    """What the report says of the check: a check run's output summary, a commit status's description."""
    link: str = ""


def first_error(text: str) -> str:
    """The first line of a report's `text` naming a fault, else its first that is no Markdown heading; empty for none."""
    lines = [line.strip() for line in text.splitlines()]
    lines = [line for line in lines if line and not line.startswith("```")]
    found = next((line for line in lines if _ERROR_LINE.search(line.lstrip("#>*- "))), None) or next(
        (line for line in lines if not line.startswith("#")), lines[0] if lines else ""
    )
    return " ".join(found.lstrip("#>*- ").split())


def dict_of(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _run_state(status: object, conclusion: object) -> str:
    if status != "completed":
        return CheckState.PENDING
    if conclusion in PASSED:
        return CheckState.PASSED
    return CheckState.FAILING if conclusion in FAILED else CheckState.PENDING


def report_of(event: str, body: bytes) -> Report | None:
    """The check a `check_run`, `check_suite` or `status` delivery reports, read from its body alone."""
    try:
        payload = dict_of(json.loads(body))
    except ValueError:
        return None
    repository = _text(dict_of(payload.get("repository")).get("full_name"))
    if event == "status":
        sha, name, raw = _text(payload.get("sha")), _text(payload.get("context")), _text(payload.get("state"))
        state, key, pulls, at = _STATUS.get(raw), f"{payload.get('id')}:{raw}", (), _text(payload.get("updated_at"))
        listed = cancelled = False
        text, link = _text(payload.get("description")), _text(payload.get("target_url"))
    elif event in ("check_run", "check_suite"):
        thing = dict_of(payload.get(event))
        sha, status, conclusion = _text(thing.get("head_sha")), thing.get("status"), thing.get("conclusion")
        name = _text(thing.get("name")) if event == "check_run" else _text(dict_of(thing.get("app")).get("slug"))
        state, key = _run_state(status, conclusion), f"{thing.get('id')}:{status}:{conclusion}"
        cancelled = conclusion == "cancelled"
        at = _text(thing.get("completed_at" if status == "completed" else "started_at") or thing.get("updated_at"))
        named = thing.get("pull_requests")
        pulls = (
            tuple(n for item in named if isinstance(n := dict_of(item).get("number"), int))
            if isinstance(named, list)
            else ()
        )
        suite = thing if event == "check_suite" else dict_of(thing.get("check_suite"))
        listed = isinstance(named, list) and bool(_text(suite.get("head_branch")))
        text = _text(dict_of(thing.get("output")).get("summary"))
        link = _text(thing.get("details_url")) or _text(thing.get("html_url"))
    else:
        return None
    if not (repository and sha and name and state):
        return None
    return Report(repository, sha, name, state, key, pulls, at, listed, cancelled, text, link)


def required_of(rules: Iterable[Mapping[str, Any]]) -> frozenset[str]:
    """The contexts the branch rules (`GET /repos/{r}/rules/branches/{b}`) require, across every status-check rule."""
    return frozenset(
        _text(check.get("context"))
        for rule in rules
        if rule.get("type") == "required_status_checks"
        for check in dict_of(rule.get("parameters")).get("required_status_checks") or []
    )


def results_of(runs: Iterable[Mapping[str, Any]], statuses: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """Each posted check's state by name, from a head's check runs and commit statuses; the worse of two of one name."""
    seen = [(_text(r.get("name")), _run_state(r.get("status"), r.get("conclusion"))) for r in runs]
    seen += [(_text(s.get("context")), _STATUS.get(_text(s.get("state")), CheckState.PENDING)) for s in statuses]
    results: dict[str, str] = {}
    for name, state in seen:
        if name not in results or _WORST.index(state) < _WORST.index(results[name]):
            results[name] = state
    return results


def no_head_checks(_repository: str, _head_ref: str) -> frozenset[str]:
    return frozenset()


def rollup(required: frozenset[str], results: Mapping[str, str]) -> CheckState:
    """`passed` when every required check passed (or none is required), `failing` on any failure, else `pending`."""
    states = {results.get(name, CheckState.PENDING) for name in required}
    if CheckState.FAILING in states:
        return CheckState.FAILING
    return CheckState.PENDING if CheckState.PENDING in states else CheckState.PASSED
