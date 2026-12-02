"""The incident opens an agent asks of the task actor.

- `PUT /api/incidents`: ask the task actor to open `incident.<type>.<key>`; it files the incident's owner task, or
  joins the one it has, records the incident on it, parks the working tasks its scope (`kinds` and `areas`, else the type's) covers on it, and publishes
  it. The answer is 202
  `{"accepted": true}` once the request is kept; the opens land as the actor makes them.
"""

from typing import TYPE_CHECKING

from starlette.requests import Request

from starpulse.contracts.api.dto.requests import IncidentRequest
from starpulse.views.adapters.inbound.api.answering import client
from starpulse.views.adapters.inbound.api.table import ApiRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import written, whole
from starpulse.views.application.commands.guard import with_request

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


def routes(api: Api) -> list[ApiRoute]:
    feed, open_incident = api.feed, api.services.open_incident

    @with_request(IncidentRequest, "Opening an incident")
    def request(incident: IncidentRequest) -> tuple[int, dict]:
        if open_incident is None:
            return 501, {"error": "this server opens no incident: its task actor is off"}
        if not incident.session:
            return 400, {"error": "an incident open names the finder's `session`"}
        owner = feed.task(feed.locate(incident.owner)[0], lean=True) if incident.owner else None
        if incident.owner and (owner is None or owner["state"] == feed.roles.done):
            return 404, {"error": f"the incident owner {incident.owner} is not an open task"}
        row = {
            "type": incident.type,
            "key": incident.key,
            "owner": owner["id"] if owner else "",
            "finder": incident.session,
            **({"failingPull": True} if incident.failing_pull else {}),
            **({"kinds": incident.kinds} if incident.kinds else {}),
            **({"areas": incident.areas} if incident.areas else {}),
        }
        open_incident(f"incident.{incident.type}.{incident.key}", row)
        return 202, {"accepted": True}

    def write(http: Request) -> tuple[int, dict]:
        return request(client(http), whole(http))

    return [WriteRoute("/incidents", ("PUT",), written("ingest", write))]
