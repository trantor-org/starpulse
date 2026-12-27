"""What the `/api/v1` board routes and the page's stream share: the task prefix, the contract report and the health.

- `GET /api/v1/doctor`: the contract report.
"""

from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.dto.report import ContractReport
from starpulse.contracts.tasks.task_keys import DEFAULT_PREFIX
from starpulse.views.adapters.inbound.api.answering import answers, seams
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.board.model.board_feed import BoardFeed


def task_prefix(feed: BoardFeed) -> str:
    """The prefix of the board's task keys (`CAP` in `CAP-12`)."""
    return (feed.keys.prefix if feed.keys else "") or DEFAULT_PREFIX


@answers("doctor")
def doctor(request: Request) -> ContractReport:
    contract = seams(request).services.contract
    return ContractReport.model_validate(contract()) if contract else ContractReport(ok=True, checks=[])


def rendered_health(state: dict) -> str:
    """One health as a stream sends it."""
    return encode("health_change", state).decode()


def health_changes(request: Request) -> Response:
    return seams(request).streams.health(request, rendered_health)
