"""Where Grafana and Temporal post, off `/api` (it is the machines' receiver, not the page's API).

- `POST /intake/grafana`: the token-guarded push of a Grafana notice, saved in-process as one `alert-notice` event under the `grafana` adapter; 404 where it or `webhook_token_env` is unset.
- `POST /intake/temporal-completion?workflow=<type>`: Temporal's completion callback for a workflow close, guarded by a producer token; 404 where unconfigured.
"""

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.results import Accepted
from starpulse.runs.adapters.inbound.ingest import MAX_BATCH_BODY
from starpulse.runs.adapters.inbound.temporal_completion import completion
from starpulse.views.adapters.inbound.api.answering import seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import pushed, returned


def grafana(request: Request) -> Accepted | None:
    hook = seams(request).services.webhook
    return None if hook is None else Accepted.model_validate(pushed(request, hook, MAX_BATCH_BODY))


def temporal_completion(request: Request) -> Accepted | None:
    events = seams(request).services.events
    if events is None:
        return None
    answered = pushed(
        request, lambda auth, _raw: completion(events, auth, request.headers, request.query_params), MAX_BATCH_BODY
    )
    return Accepted.model_validate(answered)


routes: list[ApiRoute] = [
    WriteRoute(
        "/intake/grafana",
        ("POST",),
        returned("ingest", grafana, 202, keyed=False),
        op=Op("Ingest a Grafana alert", BODIES["ingest"], "application/json", status=("202",)),
    ),
    WriteRoute(
        "/intake/temporal-completion",
        ("POST",),
        returned("ingest", temporal_completion, 201, keyed=False),
        op=Op(
            "Ingest a Temporal completion",
            BODIES["ingest"],
            query=("workflow",),
            headers=("Nexus-Operation-State", "Nexus-Link"),
            required=("workflow",),
            status=("201",),
        ),
    ),
]
