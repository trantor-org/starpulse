"""The incident opens an agent asks of the task actor.

- `PUT /api/incidents`: ask the task actor to open `incident.<type>.<key>`; it files the incident's owner task, or
  joins the one it has, records the incident on it, parks the working tasks its scope (`kinds` and `areas`, else the type's) covers on it, and publishes
  it. The answer is 202
  `{"accepted": true}` once the request is kept; the opens land as the actor makes them. An open whose `cites` names no
  ref of a kind its type `requires` answers 400 naming that kind.
"""

from typing import TYPE_CHECKING

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import refusal
from starpulse.contracts.api.dto.requests import IncidentRequest
from starpulse.contracts.api.dto.results import Accepted
from starpulse.views.adapters.inbound.api.answering import client
from starpulse.views.adapters.inbound.api.table import ApiRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import returned, whole
from starpulse.views.application.commands.guard import with_request

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


def routes(api: Api) -> list[ApiRoute]:
    feed, open_incident = api.feed, api.services.open_incident

    @with_request(IncidentRequest, "Opening an incident")
    def request(incident: IncidentRequest) -> Accepted:
        if open_incident is None:
            raise refusal(501, {"error": "this server opens no incident: its task actor is off"})
        if not incident.session:
            raise refusal(400, {"error": "an incident open names the finder's `session`"})
        cited = {ref.partition(":")[0] for ref in incident.cites}
        if missing := [kind for kind in api.services.incident_requires.get(incident.type, ()) if kind not in cited]:
            raise refusal(
                400,
                {
                    "error": f"incident {incident.type} cites no `{missing[0]}` ref: "
                    f"`[bridge.incidents.{incident.type}]` requires one in `cites`"
                },
            )
        owner = feed.task(feed.locate(incident.owner)[0], lean=True) if incident.owner else None
        if incident.owner and (owner is None or owner["state"] == feed.roles.done):
            raise refusal(404, {"error": f"the incident owner {incident.owner} is not an open task"})
        row = {
            "type": incident.type,
            "key": incident.key,
            "owner": owner["id"] if owner else "",
            "finder": incident.session,
            **({"failingPull": True} if incident.failing_pull else {}),
            **({"kinds": incident.kinds} if incident.kinds else {}),
            **({"areas": incident.areas} if incident.areas else {}),
            **({"cites": incident.cites} if incident.cites else {}),
        }
        open_incident(f"incident.{incident.type}.{incident.key}", row)
        return Accepted(accepted=True)

    def write(http: Request) -> Accepted:
        return request(client(http), whole(http))

    return [
        WriteRoute(
            "/incidents",
            ("PUT",),
            returned("ingest", write, 202),
            op=Op("Open an incident through the task actor", BODIES["ingest"], IncidentRequest, status=("202",)),
        )
    ]
