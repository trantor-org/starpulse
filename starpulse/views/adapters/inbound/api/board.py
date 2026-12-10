"""What the page asks of the Board and its deployment.

- `GET /api/doctor`: the contract report.
- `GET /api/health`: 200 when the server can serve the board, 503 naming each component that is not ready.
- `GET /api/harnesses`: the harnesses a session may start on, as `PUT /api/harnesses` last set them.
- `PUT /api/harnesses`: change the tiers and/or any harness, naming only the harnesses that change.
"""

from typing import TYPE_CHECKING

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.harnesses import Harnesses as HarnessConfig
from starpulse.contracts.api.dto.report import ContractReport, ReadyReport
from starpulse.contracts.api.dto.requests import HarnessesRequest
from starpulse.harness_telemetry.model.harnesses import Harnesses
from starpulse.views.adapters.inbound.api.answering import answers, client, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import returned, whole
from starpulse.views.application.commands.settings import put_harnesses

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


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


def routes(api: Api) -> list[ApiRoute]:
    settings = api.services.harness_settings

    def change(request: Request) -> HarnessConfig:
        return put_harnesses(client(request), whole(request), settings, api.services.scheduler)

    return [
        ReadRoute("/doctor", doctor, op=Op("The contract report", BODIES["doctor"])),
        ReadRoute(
            "/health",
            ready,
            op=Op(
                "Whether the server is ready",
                BODIES["ready"],
                extra=(("503", "application/json", "A component is not ready yet"),),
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
