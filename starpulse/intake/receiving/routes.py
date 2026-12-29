"""The intake receiver's route table: the path, body and answers of each `POST /ingest/<adapter>` a sender outside
StarPulse posts to. The receiver's adapters take their names and event types from it, and the API's document
describes each route from it."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from starpulse.contracts.events.adapter_records import CloudEvent
from starpulse.runs.model import run_events

__all__ = ["AGENT", "DEFAULT_PORT", "DEPLOY", "GITHUB", "GRAFANA", "JOB", "ROUTES", "IntakeRoute"]

#: The port the receiver listens on when the `github` adapter's settings name none.
DEFAULT_PORT = 8767


class CloudEventV1(CloudEvent):
    """A CloudEvents 1.0 event as the intake receiver takes it, one to a post."""

    id: str = Field(min_length=1, description="The event id; a post sent again keeps it.")


class GitHubDelivery(BaseModel):
    """A GitHub webhook's payload: a JSON object, as GitHub documents it for the event."""

    model_config = ConfigDict(extra="allow")


class IntakeRoute(NamedTuple):
    """One route: `body` is the model of its JSON body, sent as `media`; `answers` says what each status means; a
    CloudEvent route takes a producer's bearer token, the `types` of events that name no machine and, with `machines`, an
    event of any machine the adapter's row keeps;
    `headers` are the request headers the route requires."""

    adapter: str
    summary: str
    description: str
    media: str
    body: type[BaseModel]
    answers: Mapping[int, str]
    types: tuple[str, ...] = ()
    machines: bool = False
    headers: Mapping[str, str] = MappingProxyType({})

    @property
    def path(self) -> str:
        return f"/ingest/{self.adapter}"


_HELD = {202: "The stream holds it."}
_REFUSED = {
    404: "The route's adapter is not enabled.",
    408: "The body did not arrive in time.",
    413: "The body is too large.",
    503: "The store or the stream cannot take it now; send it again.",
}
_PRODUCER_ANSWERS = MappingProxyType(
    _HELD
    | {
        400: "Not a CloudEvent, or not an event the adapter keeps.",
        401: "Not the password of the route's adapter.",
    }
    | _REFUSED
)
_CLOUDEVENT = (
    "One CloudEvent with the adapter's password as its bearer token, its `source` the sender's own name. Served by the "
    "intake receiver, not under /api/v1: intake routes are not versioned."
)

JOB = IntakeRoute(
    "job",
    "Publish job event",
    f"{_CLOUDEVENT} The event is a run's step, a workflow's own fact or an event of a machine the adapter keeps.",
    "application/cloudevents+json",
    CloudEventV1,
    _PRODUCER_ANSWERS,
    types=(*run_events.EVENTS, *run_events.WORKFLOW_EVENTS),
    machines=True,
)


def _machine_route(adapter: str) -> IntakeRoute:
    return IntakeRoute(
        adapter,
        f"Publish {adapter} event",
        f"{_CLOUDEVENT} The event is one of a machine the adapter keeps.",
        "application/cloudevents+json",
        CloudEventV1,
        _PRODUCER_ANSWERS,
        machines=True,
    )


DEPLOY, GRAFANA, AGENT = map(_machine_route, ("deploy", "grafana", "agent"))
GITHUB = IntakeRoute(
    "github",
    "Receive GitHub webhook delivery",
    "A delivery of the GitHub App's webhook, signed with its secret. Served by the intake receiver, not under /api/v1.",
    "application/json",
    GitHubDelivery,
    MappingProxyType(
        _HELD
        | {
            204: "An event or a repository the adapter does not take; nothing is held.",
            400: "No delivery id, or a body that is not a JSON object.",
            401: "A missing or wrong signature.",
        }
        | _REFUSED
    ),
    headers=MappingProxyType(
        {
            "X-Hub-Signature-256": "`sha256=` and the HMAC of the raw body under the webhook's secret.",
            "X-GitHub-Event": "The delivery's event name.",
            "X-GitHub-Delivery": "The delivery's id; a delivery sent again keeps it.",
        }
    ),
)

ROUTES = (JOB, DEPLOY, GRAFANA, AGENT, GITHUB)
