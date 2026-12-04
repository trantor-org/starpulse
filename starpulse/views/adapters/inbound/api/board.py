"""What the page asks of the Board and its deployment.

- `GET /api/doctor`: the contract report.
- `GET /api/health`: 200 when the server can serve the board, 503 naming each component that is not ready.
- `GET /api/harnesses`: the harnesses a session may start on, as `PUT /api/harnesses` last set them.
- `PUT /api/harnesses`: change the tiers and/or any harness, naming only the harnesses that change.
"""

from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.dto.harnesses import Harnesses as HarnessConfig
from starpulse.contracts.api.dto.report import ContractReport, ReadyReport
from starpulse.harness_telemetry.model.harnesses import Harnesses
from starpulse.views.adapters.inbound.api.answering import answer, client, reading, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import returned, whole
from starpulse.views.application.commands.settings import put_harnesses
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


@reading
def doctor(request: Request) -> Response:
    contract = seams(request).services.contract
    report = ContractReport.model_validate(contract()) if contract else ContractReport(ok=True, checks=[])
    return answer(request, encode("doctor", report))


@reading
def ready(request: Request) -> Response:
    judge = seams(request).services.ready
    report = ReadyReport.model_validate(judge()) if judge else ReadyReport(ready=True, components={})
    return answer(request, encode("ready", report), 200 if report.ready else 503)


@reading
def harnesses(request: Request) -> Response:
    kept = seams(request).services.harness_config() or Harnesses((), {})
    return answer(request, encode("harnesses", HarnessConfig.model_validate(kept.as_json())))


def routes(api: Api) -> list[ApiRoute]:
    settings = api.services.harness_settings

    def change(request: Request) -> HarnessConfig:
        return put_harnesses(client(request), whole(request), settings)

    return [
        ReadRoute("/doctor", doctor),
        ReadRoute("/health", ready),
        ReadRoute("/harnesses", harnesses),
        WriteRoute("/harnesses", ("PUT",), returned("harnesses", change)),
    ]
