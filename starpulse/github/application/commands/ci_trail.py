"""A task's pull requests as moves of the shipped `ci` machine, published to `machine:events`.

GitHub answers what a pull request is now, not what it went through. `parse` keeps the parts of that answer that say
when it was opened, pushed to, force-pushed, checked, conflicted, merged and closed, and `steps` turns them into the machine's
events in order. `CiTrail` publishes each step under an id made of the pull request and the fact (`ci:<url>:push:<sha>`),
so every poll is idempotent: a step is skipped while its id is in the outbox or the history, and the log is the only history kept.

GitHub dates a push, a force-push, a check suite, a merge and a close. It dates neither an earlier attempt of a re-run suite nor
a conflict, so a conflict is stamped by the poll that first saw it and an earlier attempt takes the time of the step
before it. A conflict is left only by a new head, because the machine leaves Conflicting by REBASED alone.
"""

import logging
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from starpulse.event_log.log import events
from starpulse.event_log.schema.stamps import epoch_of

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.log.event_log import EventLog

logger = logging.getLogger(__name__)

MACHINE = "ci"
ACTOR = "github"
#: The pull request's own machine, which the events consumer drops suite passes from; a pass in this trail is its pass.
PULL_MACHINE = "pull-request"
#: Conclusions of a finished check suite that fail a push; cancelled, skipped, neutral and stale suites decide nothing.
_FAILED = frozenset({"FAILURE", "TIMED_OUT", "STARTUP_FAILURE"})
_DECIDING = _FAILED | {"SUCCESS"}


@dataclass(frozen=True)
class Suite:
    """One check suite of a head commit; `attempt` is the workflow run's attempt, 1 for an app that has none."""

    done: bool
    conclusion: str | None
    updated: float
    attempt: int


@dataclass(frozen=True)
class Head:
    """A head commit a push (or a force-push, `forced`) put on the branch, at `at`, and the suites it started."""

    oid: str
    at: float
    forced: bool
    suites: tuple[Suite, ...]


@dataclass(frozen=True)
class PullHistory:
    """What GitHub says of one pull request that dates its CI: opened, heads in push order, conflict, merge, close.

    `head` is the pull request's head now, which a push that started no checks makes newer than the last of `heads`;
    `passed` is that every check the base requires passed on `head`, which the suites alone cannot say: a fresh head's
    workflow suites show only once their runs start; `closed` is a close without a merge; `closed_at` is None when the
    record predates the read of its date.
    """

    url: str
    opened: float
    heads: tuple[Head, ...]
    head: str
    passed: bool
    conflicting: bool
    merged_at: float | None
    closed: bool
    closed_at: float | None


@dataclass(frozen=True)
class Step:
    """One event of the machine, with the id that makes it the same event on every poll, and the fields it carries:
    a conflict names the head it was judged at, so delivery can drop it once the pull request moved past that head."""

    event_id: str
    event: str
    at: float
    data: Mapping[str, str] | None


def _ran(suite: dict) -> bool:
    """False for an app's suite GitHub holds QUEUED for good: no workflow run backs it, so no check will report."""
    return suite["status"] == "COMPLETED" or bool(suite.get("workflowRun"))


def parse(url: str, node: dict, head: str, *, passed: bool) -> PullHistory:
    """The history in one GraphQL `pullRequest` node (the `Pull` fragment of `pull_requests`) whose head is `head`,
    whose required checks all `passed` on it.

    The node's `mergeable` judges the node's last commit: once `head` is a newer one, a push has since cleared or
    replaced that conflict, and GitHub sends no event, so the stale answer raises none for the new head."""
    chain = [item["commit"] for item in node.get("commits", {}).get("nodes", [])]
    heads: dict[str, Head] = {}
    for commit in chain:
        suites = tuple(
            Suite(
                done=suite["status"] == "COMPLETED",
                conclusion=suite["conclusion"],
                updated=epoch_of(suite["updatedAt"]),
                attempt=(suite.get("workflowRun") or {}).get("runAttempt", 1),
            )
            for suite in commit["checkSuites"]["nodes"]
            if _ran(suite)
        )
        if suites:  # a push the checks saw; a commit that started none was not a head
            started = min(epoch_of(suite["createdAt"]) for suite in commit["checkSuites"]["nodes"])
            heads[commit["oid"]] = Head(commit["oid"], started, False, suites)
    for push in node.get("timelineItems", {}).get("nodes", []):
        oid, at = push["afterCommit"]["oid"], epoch_of(push["createdAt"])
        known = heads.get(oid)
        heads[oid] = Head(oid, at, True, known.suites if known else ())
    return PullHistory(
        url=url,
        opened=epoch_of(node["createdAt"]),
        heads=tuple(sorted(heads.values(), key=lambda pushed: pushed.at)),
        head=head,
        passed=passed,
        conflicting=node.get("mergeable") == "CONFLICTING"
        and not node.get("merged")
        and not node.get("closed")
        and (not chain or chain[-1]["oid"] == head),
        merged_at=epoch_of(node["mergedAt"]) if node.get("mergedAt") else None,
        closed=bool(node.get("closed")) and not node.get("merged"),
        closed_at=epoch_of(node["closedAt"]) if node.get("closedAt") else None,
    )


def _checks(head: Head, passed: bool) -> Iterator[tuple[str, str, float | None]]:
    """The head's check events as `(id suffix, event, own time)`; a time of None is unknown, and a step never goes back.

    Its finished suites pass it only when its required checks `passed`; until then a pass waits for the next poll."""
    suites = [suite for suite in head.suites if suite.conclusion in _DECIDING or not suite.done]
    attempt = max((suite.attempt for suite in head.suites), default=1)
    finished = bool(suites) and all(suite.done for suite in suites)
    for earlier in range(1, attempt):
        yield f"checks:{head.oid}:{earlier}:fail", "CHECKS_FAILED", None
        # a suite still running was updated when its latest attempt started; a finished one does not say when
        latest = earlier + 1 == attempt and not finished
        yield (
            f"rerun:{head.oid}:{earlier + 1}",
            "RERUN",
            max(suite.updated for suite in head.suites) if latest else None,
        )
    failed = any(suite.conclusion in _FAILED for suite in suites)
    if finished and (failed or passed):
        yield (
            f"checks:{head.oid}:{attempt}:{'fail' if failed else 'pass'}",
            "CHECKS_FAILED" if failed else "CHECKS_PASSED",
            max(suite.updated for suite in suites),
        )


def steps(pull: PullHistory, *, seen_at: float, floor: float = 0.0) -> list[Step]:
    """The machine events of `pull` in order, none dated before the step ahead of it or before `floor`.

    `seen_at` stamps a conflict, which GitHub does not date.
    """
    out: list[Step] = []

    def add(key: str, event: str, at: float | None, data: Mapping[str, str] | None = None) -> None:
        previous = out[-1].at if out else floor
        out.append(Step(f"ci:{pull.url}:{key}", event, previous if at is None else max(at, previous), data))

    add("opened", "PR_OPENED", pull.opened)
    for head in pull.heads:
        add(f"{'rebase' if head.forced else 'push'}:{head.oid}", "REBASED" if head.forced else "PUSHED", head.at)
        for key, event, at in _checks(head, pull.passed and head.oid == pull.head):
            # the wake line of a pass reads like the last head's without its commit
            add(key, event, at, {"key": head.oid} if event == "CHECKS_PASSED" else None)
    last = pull.heads[-1].oid if pull.heads else "none"
    if pull.conflicting:
        add(f"conflict:{last}", "CONFLICTED", seen_at, {"head": pull.head} if pull.head else None)
    if pull.merged_at is not None:
        add("merged", "MERGED", pull.merged_at)
    elif pull.closed:
        add(f"closed:{last}", "CLOSED", pull.closed_at)
    return out


def _targets(step: Step) -> tuple[tuple[str, str], ...]:
    """The machines `step` moves, with the suffix that keeps its event id apart on each."""
    return ((MACHINE, ""), (PULL_MACHINE, ":pull")) if step.event == "CHECKS_PASSED" else ((MACHINE, ""),)


class CiTrail:
    """Publishes each task's pull request steps to `machine:events`, once each, for each process's append writer to place."""

    def __init__(self, log: EventLog, clock: Callable[[], float] = time.time) -> None:
        self._log = log
        self._clock = clock
        self._published: set[str] = set()
        self._conflicts: dict[str, float] = {}

    def _held(self, pending: Iterable[Step]) -> set[str]:
        """The ids of the `pending` steps whose every event the history holds: one indexed read, so a restart republishes none."""
        wanted = {step.event_id: [step.event_id + suffix for _, suffix in _targets(step)] for step in pending}
        held = self._log.history_holds([event for ids in wanted.values() for event in ids]) if wanted else set()
        return {step for step, ids in wanted.items() if held.issuperset(ids)}

    def record(self, pulls: Mapping[str, Sequence[PullHistory]]) -> None:
        """Publish the steps of each task's pull requests, oldest pull request first, that were not published before.

        A task's steps stop at the first the log refuses, so the log never holds a task's steps out of order; the
        next poll sends the rest.
        """
        now = self._clock()
        for task, histories in pulls.items():
            floor = 0.0
            for pull in sorted(histories, key=lambda pull: pull.opened):
                if pull.conflicting:
                    seen_at = self._conflicts.setdefault(pull.url, now)
                else:
                    seen_at = self._conflicts.pop(pull.url, now)
                pending = steps(pull, seen_at=seen_at, floor=floor)
                self._published |= self._held(step for step in pending if step.event_id not in self._published)
                for step in pending:
                    floor = step.at
                    if step.event_id in self._published:
                        continue
                    refused = any(
                        events.publish(
                            machine,
                            step.event,
                            actor=ACTOR,
                            task=task,
                            now=step.at,
                            event_id=step.event_id + suffix,
                            data=step.data,
                            log=self._log,
                        )
                        is None
                        for machine, suffix in _targets(step)
                    )
                    if refused:
                        logger.warning("ci trail: the log refused %s; %s resumes at the next poll", step.event_id, task)
                        break
                    self._published.add(step.event_id)
                else:
                    continue
                break
