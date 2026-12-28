"""The incident opens an agent asks of the task actor.

- `POST /api/v1/incidents`: ask the task actor to open `incident.<topic>.<key>` (`type` is the
  topic); it files the incident's owner task, or joins the one it has, records the incident on it, parks the finder's task
  on it, and publishes it. The answer is 202 `{"accepted": true}` once the request is kept; the opens land as the actor
  makes them. An open whose `cites` names no ref of a kind its topic `requires` answers 400 naming that kind, and one on a
  topic the config declares no table for answers 400 naming the declared ones.
"""

from typing import TYPE_CHECKING

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import (
    IncidentCitesNothing,
    IncidentOwnerNotOpen,
    IncidentTopicUndeclared,
    NoIncidentOpen,
    NoIncidentSession,
)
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
            raise NoIncidentOpen().refused()
        if not incident.session:
            raise NoIncidentSession().refused()
        topics = api.services.incident_requires
        if incident.type not in topics:
            raise IncidentTopicUndeclared(topic=incident.type, declared=sorted(topics)).refused()
        cited = {ref.partition(":")[0] for ref in incident.cites}
        if missing := [kind for kind in topics[incident.type] if kind not in cited]:
            raise IncidentCitesNothing(incident=incident.type, kind=missing[0]).refused()
        owner = feed.task(feed.locate(incident.owner)[0], lean=True) if incident.owner else None
        if incident.owner and (owner is None or owner["state"] == feed.roles.resting_end):
            raise IncidentOwnerNotOpen(owner=incident.owner).refused()
        row = {
            "type": incident.type,
            "key": incident.key,
            "owner": owner["id"] if owner else "",
            "finder": incident.session,
            "failure": incident.failure,
            **({"failingPull": True} if incident.failing_pull else {}),
            **({"cites": incident.cites} if incident.cites else {}),
        }
        open_incident(f"incident.{incident.type}.{incident.key}", row)
        return Accepted(accepted=True)

    def write(http: Request) -> Accepted:
        return request(client(http), whole(http))

    return [
        WriteRoute(
            "/v1/incidents",
            ("POST",),
            returned("v1_incident", write, 202),
            op=Op(
                "Create incident",
                BODIES["v1_incident"],
                IncidentRequest,
                status=("202",),
                description="Open an incident through the task actor",
            ),
        )
    ]
