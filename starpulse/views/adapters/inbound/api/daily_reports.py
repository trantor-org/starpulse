"""Daily reports.

- `GET /api/daily-reports?machine=&since=&until=`: one machine's counts and summed durations of its moves over a range
  of local days, summed per `bucket` (day, month, year or the range) from the stored daily rows, keeping the moves out of
  `state` when named, paged by `offset` and `limit` (422 for a missing machine or range, or a range backwards).
"""


from starlette.requests import Request
from starlette.responses import Response

from starpulse.views.adapters.inbound.api.answering import answer, query, reading, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.application.commands.daily_reports import daily_reports_list
from starpulse.views.model.encoding import encode


@reading
def listed(request: Request) -> Response:
    return answer(request, encode("daily_reports", daily_reports_list(query(request), seams(request).history)), 200)


routes: list[ApiRoute] = [
    ReadRoute(
        "/daily-reports",
        listed,
        frozenset({"offset", "limit", "machine", "since", "until", "state", "bucket"}),
    )
]
