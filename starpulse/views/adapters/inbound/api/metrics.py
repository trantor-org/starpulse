"""`GET /metrics`: the Prometheus text of what this process alone holds. It is no `/api` route: Prometheus scrapes the
path by its convention. The board's figures are the `contexts` worker's (`runtime.workers.board_figures`).
"""

from typing import TYPE_CHECKING

from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import Response

from starpulse.event_log.metrics import series
from starpulse.views.adapters.inbound.api.answering import answer, reading, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.adapters.outbound import hook_posts, request_durations, write_durations
from starpulse.views.adapters.outbound.gc_pauses import PAUSES
from starpulse.views.adapters.outbound.process_metrics import process_gauges

if TYPE_CHECKING:  # annotation only: routing imports this module lazily
    from starpulse.views.adapters.inbound.api.routing import Api


def render(api: Api) -> str:
    return (
        (api.page_gauge() if api.page_gauge else "")
        # what this process counts itself; it imports the skill series and folds none, so theirs stay the folder's
        + series.exposition(skip=("skill_cost",))
        + process_gauges()
        + PAUSES.exposition()
        + request_durations.exposition()
        + write_durations.exposition()
        + hook_posts.exposition()
    )


@reading
def prometheus(request: Request) -> Response:
    page = seams(request).exposition
    response = answer(request, page.current(), content_type="text/plain; version=0.0.4; charset=utf-8")
    response.background = BackgroundTask(
        page.refresh_if_due
    )  # after the last byte: the render must not slow this answer
    return response


routes: list[ApiRoute] = [
    ReadRoute("/metrics", prometheus),
]
