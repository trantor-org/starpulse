"""A check or pull request delivery as the `pr-checks` events of its head: each check's report and the head's rollup.

`HeadChecks.plan` reads what a delivery alone cannot say (the open pull requests of its commit, the base branch's
required checks, every check posted on the head) and returns the events to publish. A head is also required to pass
the checks `head_required` names for its branch. A check `summaries` names for its repository only sums up others, so
its failure is not named once another required check has failed. The base's required set is cached per
base branch and read again on each `pull_request` delivery, so a ruleset is never polled. A head's pull requests and posted
checks are read once, then kept current by the deliveries, and a delivery whose payload names only unlinked pull requests
reads nothing. While GitHub's quota is spent no read is made. A head's rollup is published
only when its state changes or a required check fails again at a time not seen before (or, with no time, in a report not seen before; a cancelled check is no such failure once the head has named one), and only for a pull request that is not a draft
(a draft gets the verdict alone, over the base's required checks and any head check it posted)
and a commit that is still the head its last `pull_request` delivery or pull request read named: a late check of a replaced commit would swap the rollup back and forth with the new head's.
The rollup last published is kept in memory and, after a reload, read back through `published`.
A check that posts pending after a final result on a head whose rollup is failing is a rerun of that head: its failures read pending until they report again.
A ruleset change is no delivery here: the `pull-reads` consumer finds the head it turned failing and `turned_failing` names its rollup.
"""

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from starpulse.contracts.values.pull_values import CheckState
from starpulse.contracts.values.record import REASON_CAP
from starpulse.event_log.schema.stamps import iso_utc
from starpulse.github.adapters.outbound.rest import RateLimited
from starpulse.github.model.checks import (
    HeadRequired,
    Report,
    dict_of,
    first_error,
    no_head_checks,
    report_of,
    rollup,
)
from starpulse.github.model.events import SOURCE
from starpulse.github.ports.events import Head, Links, Published, Reader

__all__ = ["HeadChecks", "Plan"]

MACHINE = "pr-checks"
PULL_MACHINE = "pull-request"
#: The checks verdict event of each rollup state.
_VERDICTS: dict[str, str] = {
    CheckState.PENDING: "CHECKS_PENDING",
    CheckState.PASSED: "CHECKS_PASSED",
    CheckState.FAILING: "CHECKS_FAILED",
}
#: The `pull_request` actions that move a head or make it ready, and so call for a fresh rollup.
_HEAD_MOVED = frozenset({"opened", "reopened", "synchronize", "ready_for_review", "converted_to_draft"})
_FINAL = frozenset({CheckState.PASSED, CheckState.FAILING})
#: The most heads whose pull requests and results are kept.
_KEPT = 512


@dataclass(frozen=True)
class Plan:
    """The `events` to post for a delivery; `settle` records that the rollups among them were posted."""

    events: list[dict[str, Any]]
    settle: Callable[[], None]


def _put(cache: dict[Any, Any], key: Any, value: Any) -> None:
    """Remember `value`, forgetting the oldest entry past `_KEPT`."""
    cache[key] = value
    while len(cache) > _KEPT:
        del cache[next(iter(cache))]


def _event(
    kind: str, task: str, identity: tuple[object, ...], data: dict[str, Any], machine: str = MACHINE
) -> dict[str, Any]:
    digest = hashlib.sha256("\0".join(map(str, (kind, *identity))).encode()).hexdigest()
    return {
        "specversion": "1.0",
        "id": f"{SOURCE}:{machine}:{digest[:40]}",
        "source": SOURCE,
        "type": kind,
        "subject": task,
        "machine": machine,
        "actor": SOURCE,
        "data": data,
    }


def _rollup_event(
    task: str,
    pull: tuple[str, int],
    sha: str,
    key: str,
    state: str,
    required: frozenset[str],
    unfinished: list[str],
    results: Mapping[str, str],
) -> dict[str, Any]:
    repository, number = pull
    data = {
        "repository": repository,
        "pr": number,
        "sha": sha,
        "state": state,
        "required": sorted(required),
        "unfinished": unfinished,
    }
    if state == CheckState.FAILING:  # a failure no report named says which checks
        data["reason"] = ", ".join(sorted(name for name in required if results.get(name) == state))
    return _event(f"ROLLUP_{state.upper()}", task, (repository, number, sha, state, key), data)


def _failure(check: object, at: object) -> str:
    """A failure is the check and its time, as the wake line names it: two posters' runs failing in one second are one."""
    return f"{check}@{at}" if check and at else ""


def _moved_head(event: str, body: bytes) -> tuple[str, str, Head, str] | None:
    """`(repository, sha, head, action)` of a `pull_request` delivery that moves or readies a head, else None."""
    try:
        payload = dict_of(json.loads(body))
    except ValueError:
        return None
    action, pull = payload.get("action"), dict_of(payload.get("pull_request"))
    repository = dict_of(payload.get("repository")).get("full_name")
    head, base, number = dict_of(pull.get("head")), dict_of(pull.get("base")).get("ref"), pull.get("number")
    sha = head.get("sha")
    if event != "pull_request" or action not in _HEAD_MOVED or not (repository and sha and base and number):
        return None
    return repository, sha, Head(number, base, bool(pull.get("draft")), str(head.get("ref") or "")), action


class HeadChecks:
    def __init__(
        self,
        reader: Reader,
        clock: Callable[[], float] = time.time,
        published: Published = lambda *_: None,
        head_required: HeadRequired = no_head_checks,
        summaries: Callable[[str], frozenset[str]] = lambda _: frozenset(),
    ) -> None:
        self._reader, self._clock, self._published = reader, clock, published
        self._head_required, self._summaries = head_required, summaries
        self._limited_until = 0.0
        self._heads: dict[tuple[str, str], list[Head]] = {}
        self._results: dict[tuple[str, str], dict[str, str]] = {}
        self._stamps: dict[tuple[str, str], dict[str, str]] = {}
        self._required: dict[tuple[str, str], frozenset[str]] = {}
        self._last: dict[tuple[str, int], tuple[str, str, str]] = {}
        self._pushed: dict[tuple[str, int], str] = {}
        self._told: dict[tuple[str, int], tuple[str, str, bool, bool]] = {}

    def _required_of(self, repository: str, base: str, *, fresh: bool) -> frozenset[str]:
        if fresh or (repository, base) not in self._required:
            self._required[repository, base] = self._reader.required(repository, base)
        return self._required[repository, base]

    def plan(self, event: str, body: bytes, links: Links) -> Plan:
        """The events `body` (a delivery of `event`) calls for. Raises `OSError` when a GitHub read fails, with nothing planned,
        and `RateLimited` without a read while the quota is spent."""
        if self._clock() < self._limited_until:
            raise RateLimited(403, "(quota spent)", self._limited_until)
        try:
            return self._plan(event, body, links)
        except RateLimited as exc:
            self._limited_until = exc.until
            raise

    def forget(self, event: str, body: bytes) -> None:
        """Drop what is kept of the head a `pull_request` delivery is about: it may be closed, drafted or readied."""
        if event != "pull_request":
            return
        try:
            payload = dict_of(json.loads(body))
        except ValueError:
            return
        key = (
            dict_of(payload.get("repository")).get("full_name"),
            dict_of(dict_of(payload.get("pull_request")).get("head")).get("sha"),
        )
        self._heads.pop(key, None)
        self._results.pop(key, None)
        self._stamps.pop(key, None)

    def _last_of(self, task: str, repository: str, number: int) -> tuple[str, str, str] | None:
        """The pull request's last published rollup as `(sha, state, failure)`, from `published` when memory has none."""
        if (repository, number) not in self._last and (data := self._published(task, repository, number)) is not None:
            self._last[repository, number] = (
                str(data.get("sha")),
                str(data.get("state")),
                _failure(data.get("check"), data.get("at")),
            )
        return self._last.get((repository, number))

    def _heads_of(self, repository: str, sha: str, report: Report, links: Links) -> list[Head]:
        """The open pull requests of the head, read once per commit; none when the payload names only unlinked ones.
        The read names only pull requests whose head is `sha`, so it marks `sha` pushed before their `pull_request` delivery does.
        A branch check listing no pull request reads none either (a `gh-pages` or merge-queue commit), unless a
        `pull_request` delivery named `sha`: a fork's pull request is never listed."""
        if report.pulls and not any(links.task_for(repository, number) for number in report.pulls):
            return []
        if report.listed and not report.pulls and sha not in self._pushed.values():
            return []
        if (repository, sha) not in self._heads:
            _put(self._heads, (repository, sha), self._reader.pulls(repository, sha))
            for head in self._heads[repository, sha]:
                _put(self._pushed, (repository, head.number), sha)
        return self._heads[repository, sha]

    def _stale(self, repository: str, sha: str, report: Report) -> bool:
        """Whether `report` is older than what is kept for its check: a replay after a stall, already overtaken."""
        kept = self._stamps.get((repository, sha), {}).get(report.name)
        if not (kept and report.at):
            return False
        held = self._results.get((repository, sha), {}).get(report.name)
        return report.at < kept or (report.at == kept and held in _FINAL and report.state not in _FINAL)

    def _results_of(self, repository: str, sha: str, report: Report | None, required: frozenset[str]) -> dict[str, str]:
        """What was posted on the head: read once, then kept current by each delivery, which `_plan` has checked is no older than what is kept."""
        key = repository, sha
        if key not in self._results:
            read_at = iso_utc(self._clock())
            seen = self._reader.results(repository, sha, required)
            # a result the read found finished is as new as the read, so an older report replayed after a stall is stale
            stamps = {name: read_at for name, state in seen.items() if state in _FINAL}
            if report is not None and seen.get(report.name) not in _FINAL:
                seen[report.name], stamps[report.name] = report.state, report.at
            _put(self._results, key, seen)
            _put(self._stamps, key, stamps)
        elif report is not None:
            self._results[key][report.name] = report.state
            self._stamps[key][report.name] = report.at or self._stamps[key].get(report.name, "")
        return self._results[key]

    def _plan(self, event: str, body: bytes, links: Links) -> Plan:
        report = report_of(event, body)
        if report is not None and self._stale(report.repository, report.sha, report):
            return Plan([], lambda: None)
        if report is not None:
            repository, sha, key = report.repository, report.sha, report.key
            heads, fresh = self._heads_of(repository, sha, report, links), False
        elif (moved := _moved_head(event, body)) is not None:
            repository, sha, head, key = moved
            heads, fresh = [head], True
            _put(self._pushed, (repository, head.number), sha)
        else:
            self.forget(event, body)
            return Plan([], lambda: None)
        if report is None:
            self.forget(event, body)
        rerun = (
            report is not None
            and report.state == CheckState.PENDING
            and self._results.get((report.repository, report.sha), {}).get(report.name) in _FINAL
        )
        events: list[dict[str, Any]] = []
        rolled: dict[tuple[str, int], tuple[str, str, str]] = {}
        told: dict[tuple[str, int], tuple[str, str, bool, bool]] = {}
        bases = {head.base for head in heads if links.task_for(repository, head.number) is not None}
        required_by = {base: self._required_of(repository, base, fresh=fresh) for base in sorted(bases)}
        named = {head.number: self._head_required(repository, head.ref) for head in heads}
        # the head's results are kept once for every pull request it heads
        wanted = frozenset().union(*required_by.values(), *named.values())
        for head in heads:
            task = links.task_for(repository, head.number)
            if task is None:
                continue
            required = required_by[head.base] | named[head.number]
            replaced = (
                self._pushed.get((repository, head.number), sha) != sha
            )  # a late check of a commit a push replaced
            results = {} if replaced else self._results_of(repository, sha, report, wanted)
            if report is not None:  # the state a first read found finished outvotes the report it was read for
                data = {
                    "repository": repository,
                    "pr": head.number,
                    "sha": sha,
                    "name": report.name,
                    "state": results.get(report.name, report.state),
                }
                events.append(
                    _event(
                        "CHECK_REPORTED",
                        task,
                        (repository, head.number, report.name, key),
                        data | {"required": report.name in required},
                    )
                )
            if head.draft:  # a head check is built for a ready head, so a draft owes only one it posted
                required = required_by[head.base] | (named[head.number] & results.keys())
            if replaced or (head.draft and not required):
                continue
            last = self._last_of(task, repository, head.number)
            if (
                rerun and last is not None and last[:2] == (sha, CheckState.FAILING)
            ):  # a check posted again: the head's run restarted, so its failures are being redone
                results.update(
                    {name: CheckState.PENDING for name, seen in results.items() if seen == CheckState.FAILING}
                )
            state, unfinished = self._rollup(required, results)
            # the failure the head's rollup last named, which a cancelled check does not replace
            named_before = last[2] if last and last[:2] == (sha, state) else ""
            summed = (  # a summary check is no news once another required check has failed
                report is not None
                and report.name in self._summaries(repository)
                and any(results.get(name) == CheckState.FAILING for name in required - {report.name})
            )
            refailed = (
                state == CheckState.FAILING
                and report is not None
                and report.state == CheckState.FAILING
                and report.name in required
                and not (report.cancelled and named_before)
                and not summed
            )
            answer = (_failure(report.name, report.at) or key) if refailed and report is not None else ""
            mark = (sha, state, answer)
            settled = all(results.get(name) in _FINAL for name in required)  # all have finished
            verdict = (sha, state, settled, head.draft)
            if verdict != self._told.get((repository, head.number)):
                told[repository, head.number] = verdict
                failed = sorted(name for name in required if results.get(name) == CheckState.FAILING)
                events.append(
                    self._verdict(task, repository, head.number, verdict, key, answer or named_before, failed)
                )
            if head.draft or last == mark or (last is not None and last[:2] == mark[:2] and not refailed):
                continue
            rolled[repository, head.number] = mark
            pull = repository, head.number
            event_of_head = _rollup_event(task, pull, sha, key, state, required, unfinished, results)
            if refailed and report is not None:  # the wake line reads alike without them
                said = first_error(report.text) or report.link
                reason = f"{report.name}: {said}" if said else report.name
                event_of_head["data"] |= {"check": report.name, "at": report.at or None, "reason": reason[:REASON_CAP]}
            events.append(event_of_head)

        def settle() -> None:
            self._last.update(rolled)
            for pull, verdict in told.items():
                _put(self._told, pull, verdict)

        return Plan(events, settle)

    def turned_failing(
        self,
        task: str,
        pull: tuple[str, int, str],
        head: str,
        required: frozenset[str],
        results: Mapping[str, str],
        key: str,
    ) -> Plan:
        """The `ROLLUP_FAILING` of `head`, which a rule change turned failing, `pull` being its `(repository, number, base)`.
        Settling it keeps this rollup as the last published and forgets what was read under the old rules, so the next
        delivery reads the new required set and every result it names."""
        repository, number, base = pull
        state, unfinished = self._rollup(required, results)

        def settle() -> None:
            self._required.pop((repository, base), None)
            self._results.pop((repository, head), None)  # read under the old set, it may lack a commit status
            self._stamps.pop((repository, head), None)
            self._told.pop((repository, number), None)
            self._last[repository, number] = head, state, ""

        rolled = _rollup_event(task, (repository, number), head, key, state, required, unfinished, results)
        return Plan([rolled], settle)

    @staticmethod
    def _verdict(
        task: str,
        repository: str,
        number: int,
        verdict: tuple[str, str, bool, bool],
        key: str,
        failure: str,
        failed: list[str],
    ) -> dict[str, Any]:
        """The head's checks verdict as a `pull-request` event; only a failure carries `settled`, the required checks
        `failed` so far, and the `check` and `at` of its `failure` (`_failure`), without which the wake line of a
        rerun that fails again reads like the first one's. A failed verdict's id names that failure, so one sent again
        after a reload is dropped by the event log; any other names the delivery's check, so a head that passes again
        after a rerun is another event."""
        sha, state, settled, draft = verdict
        data: dict[str, Any] = {"repository": repository, "pull_request": number, "key": sha}
        data |= {"draft": True} if draft else {}
        if state == CheckState.FAILING:
            data |= {"settled": settled, "failed": failed}
            check, named, at = failure.rpartition("@")
            if named:
                data |= {"check": check, "at": at}
        named_by = failure or key if state == CheckState.FAILING else key
        return _event(_VERDICTS[state], task, (repository, number, sha, state, settled, named_by), data, PULL_MACHINE)

    @staticmethod
    def _rollup(required: frozenset[str], seen: Mapping[str, str]) -> tuple[str, list[str]]:
        return rollup(required, seen), sorted(name for name in required if seen.get(name) != CheckState.PASSED)
