"""`GET /metrics`: the Prometheus text of the gauges this process serves. It is no `/api` route: Prometheus scrapes the
path by its convention.
"""

from typing import TYPE_CHECKING

from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import Response

from starpulse.views.adapters.inbound.api.answering import answer, reading, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.adapters.outbound import agent_steps, request_durations, write_durations
from starpulse.views.adapters.outbound.gc_pauses import PAUSES
from starpulse.views.adapters.outbound.process_metrics import process_gauges
from starpulse.views.adapters.outbound.pull_metrics import open_pulls_exposition

if TYPE_CHECKING:  # annotation only: routing imports this module lazily
    from starpulse.views.adapters.inbound.api.routing import Api


def render(api: Api) -> str:
    services = api.services
    gauges = (
        services.actor_metrics,
        services.alert_owner_metrics,
        services.flow_metrics,
        services.autopilot_metrics,
        services.storage_metrics,
        services.bridge_metrics,
        services.machine_metrics,
        services.follower_lag_metrics,
        services.skill_cost_metrics,
        services.slice_metrics,
        services.board_flow_metrics,
        services.child_cpu_metrics,
        services.follower_wake_metrics,
        services.outbox_metrics,
        services.intake_metrics,
        api.snapshots.metrics,
        api.page_gauge,
    )
    return (
        "".join(gauge() for gauge in gauges if gauge)
        + (open_pulls_exposition(services.pulls) if services.pulls else "")
        + process_gauges()
        + PAUSES.exposition()
        + request_durations.exposition()
        + write_durations.exposition()
        + agent_steps.exposition()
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
