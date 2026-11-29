"""The sweeper's `pull-divergence` kind: how long each open pull request's stored record has disagreed with GitHub.

It only observes: a difference is no correction, so it is the sweeper's `corrections` that stay 0. Each pass reads every
open record's pull request, and the base's required checks and the head's check results when the heads agree, and keeps the
time each (pull request, field) difference was first seen. A stored mergeable the record has not settled (`UNKNOWN`)
claims nothing, so it never differs, even when it never settles (the task actor reads mergeable from GitHub itself); a
draft's checks are not compared, since `HeadChecks` rolls up no draft. The age is as of the last pass, so it holds
between passes. A webhook still in flight reads as a difference only for one pass, so the alert thresholds the age
above 0.
"""

from collections.abc import Callable, Mapping
from typing import Any, Protocol

from starpulse.board.model.rollup import checks_verdict
from starpulse.github.adapters.outbound.rest import GitHubError, RateLimited
from starpulse.github.model.checks import rollup
from starpulse.sweeper.passes import Outcome

_MERGEABLE = {True: "MERGEABLE", False: "CONFLICTING"}
_SETTLED = frozenset(_MERGEABLE.values())
_VERDICT = {"passed": "pass", "failing": "failing", "pending": "pending"}


class Remote(Protocol):
    def pull(self, repository: str, number: int) -> Mapping[str, Any]: ...

    def required(self, repository: str, base: str) -> frozenset[str]: ...

    def results(self, repository: str, sha: str) -> Mapping[str, str]: ...


class Divergence:
    name = "pull-divergence"

    def __init__(self, remote: Remote, pulls: Callable[[], list[dict[str, Any]]], clock: Callable[[], float]) -> None:
        self._remote, self._pulls, self._clock = remote, pulls, clock
        self._first_seen: dict[tuple[str, int, str], float] = {}
        self._ages: dict[tuple[str, int, str], float] = {}
        self._checked = 0

    def _differences(self, record: Mapping[str, Any], required: dict[tuple[str, str], frozenset[str]]) -> list[str]:
        repository, number = record["repo"], record["number"]
        pull = self._remote.pull(repository, number)
        state = "MERGED" if pull.get("merged") else "OPEN" if pull.get("state") == "open" else "CLOSED"
        if state != "OPEN":
            return ["state"] if record["state"] != state else []
        found = []
        head = pull["head"]["sha"]
        if record["headRefOid"] != head:
            found.append("head")
        if (mergeable := _MERGEABLE.get(pull.get("mergeable"))) and record["mergeable"] in _SETTLED - {mergeable}:
            found.append("mergeable")
        if "head" not in found and not pull.get("draft"):
            base = record["baseRefName"]
            if (repository, base) not in required:
                required[repository, base] = self._remote.required(repository, base)
            verdict = _VERDICT[rollup(required[repository, base], self._remote.results(repository, head))]
            stored = checks_verdict("OPEN", record["checks"], head, record["rollup"], record["requiredChecks"])
            if stored != verdict:
                found.append("checks")
        return found

    def run(self) -> Outcome:
        now, seen, required = self._clock(), {}, {}
        records = self._pulls()
        for record in records:
            try:
                fields = self._differences(record, required)
            except RateLimited:
                raise
            except GitHubError:
                seen |= {
                    key: since
                    for key, since in self._first_seen.items()
                    if key[:2] == (record["repo"], record["number"])
                }
                continue
            for field in fields:
                key = (record["repo"], record["number"], field)
                seen[key] = self._first_seen.get(key, now)
        self._first_seen, self._checked = seen, len(records)
        self._ages = {key: now - since for key, since in seen.items()}
        return Outcome(sampled=len(records))

    def exposition(self) -> str:
        lines = [
            "# HELP starpulse_pull_divergence_checked_pulls Open pull requests the last pass compared with GitHub.",
            "# TYPE starpulse_pull_divergence_checked_pulls gauge",
            f"starpulse_pull_divergence_checked_pulls {self._checked}",
            "# HELP starpulse_pull_divergence_seconds Seconds a stored open pull request's field has differed from GitHub's.",
            "# TYPE starpulse_pull_divergence_seconds gauge",
        ]
        lines += [
            f'starpulse_pull_divergence_seconds{{repo="{repo}",number="{number}",field="{field}"}} {age}'
            for (repo, number, field), age in self._ages.items()
        ]
        return "\n".join(lines) + "\n"
