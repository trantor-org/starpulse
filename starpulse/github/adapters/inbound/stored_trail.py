"""The CI trail GitHub's adapter publishes: each task's pull requests, as the CI detail the store holds of them reads."""

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from starpulse.contracts.values.pull_values import CheckResult
from starpulse.github.application.commands.ci_trail import PullHistory, parse
from starpulse.github.model.verdict import checks_verdict
from starpulse.pulls.adapters.outbound.pull_requests import pull_record
from starpulse.pulls.adapters.outbound.pulls import PullStore

__all__ = ["StoredTrail"]


class Recorder(Protocol):
    """`CiTrail`: publishes the steps of each task's pull request histories."""

    def record(self, pulls: Mapping[str, Sequence[PullHistory]]) -> None: ...


def _passed(record: Mapping[str, Any]) -> bool:
    """Whether every check the base requires passed on the record's head: its rollup says so while open, and a merge
    could not have happened otherwise."""
    return (
        record["state"] == "MERGED"
        or checks_verdict(
            record["state"], record["checks"], record["headRefOid"], record["rollup"], record["requiredChecks"]
        )
        == CheckResult.PASS
    )


class StoredTrail:
    """Publishes through `trail` the history of each named pull request `pulls` holds CI detail of."""

    def __init__(self, trail: Recorder, pulls: PullStore) -> None:
        self._trail, self._pulls = trail, pulls

    def record(self, tasks: Mapping[str, Sequence[str]]) -> None:
        self._trail.record(
            {task: [found for url in urls if (found := self._history(url))] for task, urls in tasks.items()}
        )

    def _history(self, url: str) -> PullHistory | None:
        record = pull_record(self._pulls, url, detailed=True)
        if not record or not record["detail"]:
            return None
        closed = {"closed": record["state"] == "CLOSED"}  # the state outranks a stale flag
        return parse(url, record["detail"]["ci"] | closed, record["headRefOid"], passed=_passed(record))
