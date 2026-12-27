"""The read routes' bodies and statuses: each takes the stores it reads and answers `(bytes, status)`."""

import logging
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any

from starpulse.contracts.pulls.pull_urls import Changes, pull_at
from starpulse.history.model.spend import PEER_HOURS, task_spend
from starpulse.views.model.encoding import encode

logger = logging.getLogger(__name__)

_NO_TELEMETRY = "this instance receives no harness telemetry, so it cannot report spend"
_UNREADABLE = "the telemetry log cannot be read"

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.pulls.adapters.outbound.pulls import StoredPulls
    from starpulse.views.ports.signal_folds import SignalFoldReader


def _cited(changes: Changes, links: list[str]) -> list[tuple[str, int]]:
    """The (repository, number) of each pull request page in `links`."""
    return [(pull.repo, pull.number) for url in links if (pull := pull_at(changes, url))]


def cited_pulls(changes: Changes, pulls: StoredPulls | None, links: list[str]) -> list[dict[str, Any]]:
    """The stored pull requests `links` name, each one's state and checks, so a task record shows them as the pull
    requests page does."""
    if not pulls:
        return []
    keys = _cited(changes, links)
    stored = pulls.cited(keys)
    return [stored[key] for key in keys if key in stored]


def spend_reports(
    telemetry: SignalFoldReader | None,
    tasks: Collection[str],
    now: float,
    named: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], str | None]:
    """Each of `tasks`' spend, read together: its tokens by phase (`spend.task_spend`), from its Stays' running totals,
    against its cell's stored medians, where its newest task finished in the last `PEER_HOURS`; else none and why, with
    no telemetry or a database that cannot be read. `named` is the kind, size and labels of `tasks`, when already read."""
    if telemetry is None:
        return {}, _NO_TELEMETRY
    try:
        read = telemetry.tasks_spend(tasks, now - PEER_HOURS * 3600, named=named)
    except Exception as exc:  # the event log's database is unreachable
        logger.warning("spend: stays unreadable: %s", exc)
        return {}, _UNREADABLE
    return {task: task_spend(rows, labels, norms) for task, (rows, norms, labels) in read.items()}, None


def spend_response(
    telemetry: SignalFoldReader | None, task: str, now: float, named: Mapping[str, Mapping[str, Any]] | None = None
) -> tuple[bytes, int]:
    """The body and status of `task`'s spend (`spend_reports`); no telemetry is 501, and a database that cannot be read
    503."""
    reports, refused = spend_reports(telemetry, [task], now, named)
    if refused:
        return encode("error", {"error": refused}), 501 if telemetry is None else 503
    return encode("spend", {"now": now, "window_s": PEER_HOURS * 3600, "spend": reports[task]}), 200


def task_spend_body(
    telemetry: SignalFoldReader | None, task: str, now: float, named: Mapping[str, Any]
) -> tuple[bytes, int]:
    """The body and status of `GET /api/v1/tasks/{id}/spend` for `task`, whose kind, size and labels are `named`: the
    database assembles the body. Refused as `spend_response` refuses."""
    if telemetry is None:
        return encode("error", {"error": _NO_TELEMETRY}), 501
    try:
        return telemetry.spend_reply(task, now - PEER_HOURS * 3600, named).encode(), 200
    except Exception as exc:  # the event log's database is unreachable
        logger.warning("spend: task %s unreadable: %s", task, exc)
        return encode("error", {"error": _UNREADABLE}), 503
