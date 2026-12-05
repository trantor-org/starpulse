"""Daily reports.

- `GET /api/daily-reports?machine=&since=&until=`: one machine's counts, summed durations and spend of its moves over a
  range of local days, summed per `bucket` (day, month, year or the range) from the stored daily rows, keeping the moves out of
  `state` when named, paged by `offset` and `limit` (422 for a missing machine or range, or a range backwards).
"""

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.pages import DailyReports
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.application.commands.daily_reports import daily_reports_list


@answers("daily_reports")
def listed(request: Request) -> DailyReports:
    return daily_reports_list(query(request), seams(request).history)


routes: list[ApiRoute] = [
    ReadRoute(
        "/daily-reports",
        listed,
        frozenset({"offset", "limit", "machine", "since", "until", "state", "bucket"}),
        op=Op(
            "One machine's daily report of counts and durations",
            BODIES["daily_reports"],
            required=("machine", "since", "until"),
        ),
    )
]
