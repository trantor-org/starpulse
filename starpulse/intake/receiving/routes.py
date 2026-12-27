"""The intake receiver's route table: the path, body and answers of each `POST /ingest/<adapter>` a sender outside
StarPulse posts to. The receiver's adapters take their names and event types from it, and the API's document
describes each route from it."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from starpulse.contracts.events.adapter_records import CloudEvent
from starpulse.runs.model import run_events

__all__ = ["DEFAULT_PORT", "DEPLOY", "GITHUB", "JOB", "ROUTES", "IntakeRoute"]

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
    CloudEvent route takes a producer's bearer token and the `types` of events naming `machine` (None: they name none);
    `headers` are the request headers the route requires."""

    adapter: str
    summary: str
    description: str
    media: str
    body: type[BaseModel]
    answers: Mapping[int, str]
    types: tuple[str, ...] = ()
    machine: str | None = None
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
        400: "Not a CloudEvent of a type the route takes.",
        401: "No valid producer token.",
        403: "`source` is not the token's producer.",
    }
    | _REFUSED
)
_CLOUDEVENT = (
    "One CloudEvent with a producer token, its `source` the producer's own name. Served by the intake receiver, not "
    "under /api/v1: intake routes are not versioned."
)

JOB = IntakeRoute(
    "job",
    "Publish a job event",
    f"{_CLOUDEVENT} The event is a run's step or a workflow's own fact.",
    "application/cloudevents+json",
    CloudEventV1,
    _PRODUCER_ANSWERS,
    types=(*run_events.EVENTS, *run_events.WORKFLOW_EVENTS),
)
DEPLOY = IntakeRoute(
    "deploy",
    "Publish a deploy event",
    f"{_CLOUDEVENT} The event is the `deploy` machine's.",
    "application/cloudevents+json",
    CloudEventV1,
    _PRODUCER_ANSWERS,
    types=("APPLIED", "FAILED"),
    machine="deploy",
)
GITHUB = IntakeRoute(
    "github",
    "Receive a GitHub webhook delivery",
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

ROUTES = (JOB, DEPLOY, GITHUB)
