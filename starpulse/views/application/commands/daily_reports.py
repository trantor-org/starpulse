"""The daily report of a machine: counts and summed durations by day, month, year or range."""

from collections.abc import Mapping

from starpulse.contracts.api.dto.errors import refusal
from starpulse.contracts.api.dto.pages import DailyReports
from starpulse.contracts.api.dto.requests import DailyReportListRequest
from starpulse.flow_metrics.adapters.outbound.history import HistoryStore
from starpulse.views.application.commands.guard import checked_query


def daily_reports_list(query: Mapping[str, list[str]], history: HistoryStore) -> DailyReports:
    """The buckets the `query` asks for, empty for a range with no move; 422 for a missing `machine`, `since` or
    `until`, a `since` after `until` or any other query the list does not take."""
    asked = checked_query(DailyReportListRequest, query)
    if asked.since > asked.until:
        raise refusal(422, {"error": f"since {asked.since} is after until {asked.until}"})
    items = history.daily_report(
        asked.machine, asked.since.isoformat(), asked.until.isoformat(), state=asked.state, bucket=asked.bucket
    )
    return DailyReports.model_validate({"items": items[asked.offset : asked.offset + asked.limit]})
