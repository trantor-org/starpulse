"""The ledger's occurrences.

- `GET /api/occurrences?event=`: a page of the event's ledger, newest first (`offset`, `limit` of 1 to 100): `rows`,
  `more`, `total`, and on the merge event `mergeStrip` and `mergePins`; 404 when no workflow is tied to the event.
- The same with `Accept: text/event-stream`: the newest page as the first `next` event (`head`), then one for each change
  to its rows.
"""

from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import refusal
from starpulse.contracts.api.dto.requests import OccurrenceListRequest
from starpulse.contracts.api.dto.task_graph import OccurrencePage
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.streams import or_events
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


@answers("occurrences")
def listed(request: Request) -> OccurrencePage:
    asked = checked_query(OccurrenceListRequest, query(request))
    page = seams(request).feed.ledger_rows(asked.event, asked.offset, asked.limit)
    if page is None:
        raise refusal(404, {"error": f"no ledger for {asked.event}"})
    return OccurrencePage.model_validate(page)


def changes(request: Request) -> Response:
    asked = checked_query(OccurrenceListRequest, query(request))
    render = lambda change: encode("occurrence_change", change).decode()  # noqa: E731
    return seams(request).streams.ledger_changes(request, asked.event, render)


def routes(api: Api) -> list[ApiRoute]:
    return [
        ReadRoute(
            "/occurrences",
            or_events(listed, changes),
            frozenset({"event", "offset", "limit"}),
            op=Op(
                "A page of an event's ledger, newest first",
                BODIES["occurrences"],
                required=("event",),
                extra=(
                    (
                        "200",
                        "text/event-stream",
                        "The page as JSON; with `Accept: text/event-stream`: one `next` event holding an `OccurrenceChange`, the newest page "
                        "first (`head`), then each change to its rows",
                    ),
                ),
            ),
        )
    ]
