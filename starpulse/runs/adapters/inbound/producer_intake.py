"""The sender adapters' intake: a producer's CloudEvent at `POST /ingest/<adapter>`, for `job`, `deploy`, `grafana` and `agent`.

A runner shim, an apply or an agent's program posts one CloudEvent (structured JSON) with `Authorization: Bearer <token>`, the password the
adapter's `token_env` names. The receiver answers 202 once JetStream holds it, and the adapter's consumer writes it through the CloudEvents
ingest, which checks it as it does a post to the ingest: an event of a machine the adapter's row keeps or, for `job`, a
run's or workflow's. A fault no retry mends is dead-lettered; a log that did not take the event is tried again.
"""

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any, Protocol

from sqlalchemy import Engine, Table

from starpulse.intake.declaration import Kept
from starpulse.intake.receiving import routes
from starpulse.intake.receiving.port import Delivery, Event, PermanentError, Refusal, RetryPolicy
from starpulse.runs.model import run_events

__all__ = ["JOB", "JOB_DATA", "JOB_TYPES", "ProducerIntake"]

JOB = routes.JOB.adapter
JOB_TYPES = routes.JOB.types
_MACHINE = "the machine event (`CloudEventsIngest`)"
_RUN = "a run's or workflow's entry in the run log (`CloudEventsIngest`)"
#: The `data` fields a run's or workflow's event keeps: what the ingest reads of a Step or Workflow event.
JOB_DATA: Kept = dict.fromkeys(
    ("workflow", "status", "step", "depends", *run_events.RUN_FACTS, *run_events.WORKFLOW_FACTS), _RUN
)
_ENVELOPE = dict.fromkeys(
    ("specversion", "id", "source", "type", "subject", "run", "time", "machine", "actor"),
    "the CloudEvents ingest's check and entry",
)


class Ingest(Protocol):
    """The CloudEvents ingest as this adapter uses it: `CloudEventsIngest`."""

    def owner(self, authorization: str | None) -> str | None: ...

    def write(self, name: str, sent: list[Any]) -> tuple[int, dict[str, Any]]: ...


class ProducerIntake:
    """An adapter whose POST is a sender's CloudEvent: `types` are the event types it takes that name no machine, with
    `data` the fields of their `data` it keeps, and `machines` each machine it keeps with that machine's events and the
    fields they store (`CloudEventsIngest.kept`). The delivery id is `<source>/<id>`, so a sender's retry
    of one event is no new delivery."""

    tables: Sequence[Table] = ()
    keys: Mapping[str, Sequence[str]] = {}
    retry = RetryPolicy(attempts=40, delay_s=30.0)

    def __init__(
        self,
        name: str,
        types: Sequence[str],
        events: Ingest,
        data: Kept | None = None,
        machines: Mapping[str, tuple[Collection[str], Collection[str]]] | None = None,
    ) -> None:
        self.name, self._events = name, events
        self._types: dict[str | None, Collection[str]] = {None: types}
        kept = {event: dict(data or {}) for event in types}
        for machine, (declared, fields) in (machines or {}).items():
            self._types[machine] = declared
            for event in sorted(declared):  # two machines may name one event: the ingest keeps each its own fields
                kept.setdefault(event, {}).update(dict.fromkeys(fields, _MACHINE))
        self.consumers: Mapping[str, Sequence[str]] = {"events": tuple(kept)}
        self.keeps: Mapping[str, Kept] = {
            event: {**_ENVELOPE, **{f"data.{field}": reader for field, reader in fields.items()}}
            for event, fields in kept.items()
        }

    def verify(self, header: Callable[[str], str | None], body: bytes) -> Delivery | Refusal:
        if self._events.owner(header("Authorization")) != self.name:
            return Refusal(401, "unauthorized")
        try:
            event = json.loads(body)
        except ValueError:
            return Refusal(400, "invalid")
        if not isinstance(event, dict) or not all(isinstance(event.get(key), str) for key in ("id", "source", "type")):
            return Refusal(400, "invalid")
        machine = event.get("machine")
        if not isinstance(machine, str | None) or event["type"] not in self._types.get(machine, ()):
            return Refusal(400, "undeclared")
        subject = event.get("subject") or event.get("run") or ""
        return Delivery(f"{event['source']}/{event['id']}", event["type"], subject if isinstance(subject, str) else "")

    def apply(self, consumer: str, event: Event, store: Engine) -> None:
        sent: Any = event.data
        status, answer = self._events.write(self.name, [sent])
        if status == 503:
            raise OSError(answer["error"])
        if status != 201:
            raise PermanentError(f"the ingest refused the event with {status}: {answer}")
