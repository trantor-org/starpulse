"""The read routes' bodies and statuses: each takes the stores it reads and answers `(bytes, status)`."""

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from starpulse.flow_metrics.model.level_metrics import WindowPastHistory
from starpulse.flow_metrics.model.spend import task_spend
from starpulse.github.model.pulls import pull_at
from starpulse.views.model.encoding import encode

logger = logging.getLogger(__name__)

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.pulls.adapters.outbound.pulls import PullStore
    from starpulse.views.ports.signal_folds import SignalFoldReader


def _error(message: str) -> bytes:
    return encode("error", {"error": message})


def _cited(links: list[str]) -> list[tuple[str, int]]:
    """The (repository, number) of each pull request page in `links`."""
    return [(pull.repo, pull.number) for pull in map(pull_at, links) if pull]


def cited_pulls(pulls: PullStore | None, links: Mapping[str, list[str]]) -> dict[str, list[dict[str, Any]]]:
    """By task, the stored pull requests its `links` name, without their bodies: each one's state and checks, so a task
    record shows them as the pull requests page does. All the tasks' are read together."""
    if not pulls:
        return {}
    named = {task: _cited(urls) for task, urls in links.items()}
    stored = pulls.cited([key for keys in named.values() for key in keys])
    return {task: [stored[key] for key in keys if key in stored] for task, keys in named.items()}


def task_pulls(pulls: PullStore | None, links: list[str]) -> list[dict[str, Any]]:
    """The stored pull requests `links` name, whole: each with its body and the paths it changes in `detail`."""
    if not pulls:
        return []
    return [record for repo, number in _cited(links) for record in pulls.find(repo, number, detailed=True, bodies=True)]


#: The window the per-task reads default to, in hours.
_WINDOW_HOURS = 168.0


def _hours(query: dict[str, list[str]], key: str, default: float) -> float | None:
    """The positive, finite number of hours `key` gives, `default` when absent; None for anything else."""
    try:
        hours = float(query[key][0]) if key in query else default
    except ValueError:
        return None
    return hours if 0 < hours < float("inf") else None


def _history_s(oldest: float | None, now: float) -> float:
    """The seconds of history the table holds as of `now`, `oldest` the time of its oldest signal (none: it holds none)."""
    return now - (now if oldest is None else oldest)


def spend_response(
    telemetry: SignalFoldReader | None,
    task: str,
    query: dict[str, list[str]],
    now: float,
) -> tuple[bytes, int]:
    """The body and status of `task`'s spend: its tokens by phase (`spend.task_spend`) over the last `hours`, from its
    phase rows, against its cell's peers; no telemetry is 501, and a database that cannot be read or a
    task_spend family being refolded 503.

    The oldest signal folded is where its history begins: a window that starts before it is 400 with the history's
    length (`history_s`), never answered with its missing hours as empty, as `level_response` refuses one."""
    window = _hours(query, "hours", _WINDOW_HOURS)
    if window is None:
        return _error("hours must be a positive number"), 400
    if telemetry is None:
        return _error("this instance receives no harness telemetry, so it cannot report spend"), 501
    try:
        history = _history_s(telemetry.oldest(), now)
        if window * 3600 > history:
            return encode("spend", {"error": str(WindowPastHistory(window * 3600, history)), "history_s": history}), 400
        held = telemetry.task_spend(task, now - window * 3600)
    except Exception as exc:  # the event log's database is unreachable
        logger.warning("spend: signal table unreadable: %s", exc)
        return _error("the telemetry log cannot be read"), 503
    if held is None:
        return _error("the task spend is being refolded from the spend folds: ask again shortly"), 503
    rows, peers, tasks = held
    report = task_spend(rows, tasks, peers)
    return encode("spend", {"now": now, "window_s": window * 3600, "spend": report}), 200
