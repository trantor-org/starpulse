"""What the page asks of the Board and its deployment.

- `GET /api/board`: the prefix of the board's task keys, which State plays which part and the Views `board.yaml` declares.
- `GET /api/doctor`: the contract report.
- `GET /api/health`: 200 when the server can serve the board, 503 naming each component that is not ready. With
  `Accept: text/event-stream`: the components, build and restarting as a `next` event, again each time one changes.
- `GET /api/harnesses`: the harnesses a session may start on, as `PUT /api/harnesses` last set them.
- `PUT /api/harnesses`: change the tiers and/or any harness, naming only the harnesses that change.
"""

from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.harnesses import Harnesses as HarnessConfig
from starpulse.contracts.api.dto.report import ContractReport, ReadyReport
from starpulse.contracts.api.dto.requests import HarnessesRequest
from starpulse.contracts.api.dto.snapshot import BoardRead, Roles
from starpulse.contracts.task_keys import DEFAULT_PREFIX
from starpulse.harness.model.harnesses import Harnesses
from starpulse.views.adapters.inbound.api.answering import answers, client, seams
from starpulse.views.adapters.inbound.api.streams import or_events
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import returned, whole
from starpulse.views.application.commands.settings import put_harnesses
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.views.adapters.inbound.api.routing import Api


def task_prefix(feed: BoardFeed) -> str:
    """The prefix of the board's task keys (`CAP` in `CAP-12`)."""
    return (feed.keys.prefix if feed.keys else "") or DEFAULT_PREFIX


@answers("board_read")
def board(request: Request) -> BoardRead:
    feed = seams(request).feed
    return BoardRead(
        taskPrefix=task_prefix(feed),
        roles=Roles.model_validate(feed.roles.wire()),
        views=feed.machines.get("board", {}).get("views", {}),
    )


@answers("doctor")
def doctor(request: Request) -> ContractReport:
    contract = seams(request).services.contract
    return ContractReport.model_validate(contract()) if contract else ContractReport(ok=True, checks=[])


@answers("ready", lambda report: 200 if report.ready else 503)
def ready(request: Request) -> ReadyReport:
    judge = seams(request).services.ready
    return ReadyReport.model_validate(judge()) if judge else ReadyReport(ready=True, components={})


@answers("harnesses")
def harnesses(request: Request) -> HarnessConfig:
    kept = seams(request).services.harness_config() or Harnesses((), {})
    return HarnessConfig.model_validate(kept.as_json())


def rendered_health(state: dict) -> str:
    """One health as a stream sends it."""
    return encode("health_change", state).decode()


def health_changes(request: Request) -> Response:
    return seams(request).streams.health(request, rendered_health)


def routes(api: Api) -> list[ApiRoute]:
    settings = api.services.harness_settings

    def change(request: Request) -> HarnessConfig:
        return put_harnesses(client(request), whole(request), settings, api.services.scheduler)

    return [
        ReadRoute("/board", board, op=Op("The board's task prefix, state roles and views", BODIES["board_read"])),
        ReadRoute("/doctor", doctor, op=Op("The contract report", BODIES["doctor"])),
        ReadRoute(
            "/health",
            or_events(ready, health_changes),
            op=Op(
                "Whether the server is ready",
                BODIES["ready"],
                extra=(
                    (
                        "200",
                        "text/event-stream",
                        "The readiness report; with `Accept: text/event-stream`: a `next` event holding a `Health` on connect, then one each time "
                        "the components, build or restarting change",
                    ),
                    ("503", "application/json", "A component is not ready yet"),
                ),
            ),
        ),
        ReadRoute("/harnesses", harnesses, op=Op("The harnesses and their windows", BODIES["harnesses"])),
        WriteRoute(
            "/harnesses",
            ("PUT",),
            returned("harnesses", change),
            op=Op(
                "Change the tiers and any harness, naming only the harnesses that change",
                BODIES["harnesses"],
                HarnessesRequest,
            ),
        ),
    ]
