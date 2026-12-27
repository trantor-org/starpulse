"""The `job` and `deploy` intake adapters: a producer's CloudEvent at `POST /ingest/job` or `POST /ingest/deploy`.

A runner shim or an apply posts one CloudEvent (structured JSON) with `Authorization: Bearer <token>` of its `[[producers]]`
entry. The receiver answers 202 once JetStream holds it, and the adapter's consumer writes it through the CloudEvents
ingest, which checks it as it does a post to the ingest: a run's or workflow's event for `job`, the `deploy` machine's
`APPLIED` or `FAILED` for `deploy`. A fault no retry mends is dead-lettered; a log that did not take the event is tried again.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from sqlalchemy import Engine, Table

from starpulse.intake.declaration import Kept
from starpulse.intake.declaration.stored import FIELDS
from starpulse.intake.receiving import routes
from starpulse.intake.receiving.port import Delivery, Event, PermanentError, Refusal, RetryPolicy
from starpulse.runs.model import run_events

__all__ = ["DEPLOY", "DEPLOY_DATA", "DEPLOY_TYPES", "JOB", "JOB_DATA", "JOB_TYPES", "ProducerIntake"]

JOB = routes.JOB.adapter
DEPLOY = routes.DEPLOY.adapter
JOB_TYPES = routes.JOB.types
DEPLOY_TYPES = routes.DEPLOY.types
_RUN = "a run's or workflow's entry in the run log (`CloudEventsIngest`)"
#: The `data` fields a run's or workflow's event keeps: what the ingest reads of a Step or Workflow event.
JOB_DATA: Kept = dict.fromkeys(
    ("workflow", "status", "step", "depends", *run_events.RUN_FACTS, *run_events.WORKFLOW_FACTS), _RUN
)
DEPLOY_DATA: Kept = FIELDS["deploy"]
_ENVELOPE = dict.fromkeys(
    ("specversion", "id", "source", "type", "subject", "run", "time", "machine", "actor"),
    "the CloudEvents ingest's check and entry",
)


class Ingest(Protocol):
    """The CloudEvents ingest as this adapter uses it: `CloudEventsIngest`."""

    def owner(self, authorization: str | None) -> str | None: ...

    def write(self, name: str, sent: list[Any]) -> tuple[int, dict[str, Any]]: ...


class ProducerIntake:
    """An adapter whose POST is a producer's CloudEvent: `types` are the event types it takes, `machine` the machine its
    events name (none for a run's, which name no machine), `data` the fields of an event's `data` it keeps. The delivery id is `<producer>/<id>`, so a producer's retry
    of one event is no new delivery."""

    tables: Sequence[Table] = ()
    keys: Mapping[str, Sequence[str]] = {}
    retry = RetryPolicy(attempts=40, delay_s=30.0)

    def __init__(
        self, name: str, types: Sequence[str], events: Ingest, machine: str | None = None, data: Kept | None = None
    ) -> None:
        self.name, self._types, self._events, self._machine = name, tuple(types), events, machine
        self.consumers: Mapping[str, Sequence[str]] = {"events": self._types}
        kept = {**_ENVELOPE, **{f"data.{field}": reader for field, reader in (data or {}).items()}}
        self.keeps: Mapping[str, Kept] = dict.fromkeys(self._types, kept)

    def verify(self, header: Callable[[str], str | None], body: bytes) -> Delivery | Refusal:
        if (producer := self._events.owner(header("Authorization"))) is None:
            return Refusal(401, "unauthorized")
        try:
            event = json.loads(body)
        except ValueError:
            return Refusal(400, "invalid")
        if not isinstance(event, dict) or not all(isinstance(event.get(key), str) for key in ("id", "source", "type")):
            return Refusal(400, "invalid")
        if event["source"] != producer:
            return Refusal(403, "forbidden")
        if event["type"] not in self._types:
            return Refusal(400, "undeclared")
        if event.get("machine") != self._machine:
            return Refusal(400, "invalid")
        subject = event.get("subject") or event.get("run") or ""
        return Delivery(f"{producer}/{event['id']}", event["type"], subject if isinstance(subject, str) else "")

    def apply(self, consumer: str, event: Event, store: Engine) -> None:
        sent: Any = event.data
        status, answer = self._events.write(sent["source"], [sent])
        if status == 503:
            raise OSError(answer["error"])
        if status != 201:
            raise PermanentError(f"the ingest refused the event with {status}: {answer}")
