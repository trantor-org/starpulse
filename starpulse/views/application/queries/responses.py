"""The read routes' bodies and statuses: each takes the stores it reads and answers `(bytes, status)`."""

import logging
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any

from starpulse.contracts.pull_urls import pull_at, pull_url
from starpulse.history.model.spend import PEER_HOURS, task_spend
from starpulse.pulls.model.verdict import full
from starpulse.views.model.encoding import encode

logger = logging.getLogger(__name__)

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.pulls.adapters.outbound.pulls import PullStore
    from starpulse.views.ports.signal_folds import SignalFoldReader


def _cited(links: list[str]) -> list[tuple[str, int]]:
    """The (repository, number) of each pull request page in `links`."""
    return [(pull.repo, pull.number) for pull in map(pull_at, links) if pull]


def cited_pulls(pulls: PullStore | None, links: Mapping[str, list[str]]) -> dict[str, list[dict[str, Any]]]:
    """By task, the stored pull requests its `links` name, each one's state and checks, so a task
    record shows them as the pull requests page does. All the tasks' are read together."""
    if not pulls:
        return {}
    named = {task: _cited(urls) for task, urls in links.items()}
    stored = pulls.cited([key for keys in named.values() for key in keys])
    return {task: [stored[key] for key in keys if key in stored] for task, keys in named.items()}


def task_pulls(pulls: PullStore | None, links: list[str], delivered: list[str] | None = None) -> list[dict[str, Any]]:
    """The stored pull requests `links` name, each in full as a Task's Detail serves it, and marked when its page is in
    `delivered`; with no `delivered` the read names no task and the mark stays null."""
    if not pulls:
        return []
    shipped = None if delivered is None else set(_cited(delivered))
    return [
        full(record, pull_url(repo, number)) | {"delivered": None if shipped is None else (repo, number) in shipped}
        for repo, number in _cited(links)
        for record in pulls.find(repo, number)
    ]


def spend_reports(
    telemetry: SignalFoldReader | None, tasks: Collection[str], now: float
) -> tuple[dict[str, list[dict[str, Any]]], str | None]:
    """Each of `tasks`' spend, read together: its tokens by phase (`spend.task_spend`), from its Stays' running totals,
    against the phases of its cell's peers that entered a board state in the last `PEER_HOURS`; else none and why, with
    no telemetry or a database that cannot be read."""
    if telemetry is None:
        return {}, "this instance receives no harness telemetry, so it cannot report spend"
    try:
        read = telemetry.tasks_spend(tasks, now - PEER_HOURS * 3600)
    except Exception as exc:  # the event log's database is unreachable
        logger.warning("spend: stays unreadable: %s", exc)
        return {}, "the telemetry log cannot be read"
    return {task: task_spend(rows, labels, peers) for task, (rows, peers, labels) in read.items()}, None


def spend_response(telemetry: SignalFoldReader | None, task: str, now: float) -> tuple[bytes, int]:
    """The body and status of `task`'s spend (`spend_reports`); no telemetry is 501, and a database that cannot be read
    503."""
    reports, refused = spend_reports(telemetry, [task], now)
    if refused:
        return encode("error", {"error": refused}), 501 if telemetry is None else 503
    return encode("spend", {"now": now, "window_s": PEER_HOURS * 3600, "spend": reports[task]}), 200
