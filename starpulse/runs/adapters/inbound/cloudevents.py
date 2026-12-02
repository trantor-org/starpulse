"""The CloudEvents ingest: the one public write path for a machine event, bound to Connect and gRPC.

A producer sends one CloudEvents 1.0 structured JSON event (`application/cloudevents+json`) or a JSON array of them
(`application/cloudevents-batch+json`) with `Authorization: Bearer <token>`:

    {"specversion": "1.0", "id": "e1", "source": "ci-bot", "type": "WORKTREE_READY", "subject": "PROJ-1",
     "time": "2026-10-18T22:00:00Z", "machine": "in-progress", "actor": "ci", "data": {"sha": "abc"}}

`id` is the event id, `source` the producer (its `[[producers]]` name), `type` the machine's event, `subject` the task
it moved, or the extension `run` the run it moved: exactly one of the two. `machine` and `actor` are extensions;
`time` and `data` (a JSON object under `MAX_DATA`) are optional. Each token belongs to one producer, which writes only
its own machines and actors. A batch is checked whole before any entry is appended, so a refused entry writes none. A 503 is not checked ahead: entries before the one the log refused stay committed.

A run's Step event rides the same ingest: `type` is `StepStarted` or `StepFinished`, there is no `machine`, `subject`
is the run id and `data` carries `workflow`, `status` and, for a step's entry, `step` and `depends`. It lands on the
runs stream under the producer's name as its `instance`, and a producer needs no machines to post it.

A qa lens's verdict does too: `type` is `VerdictRecorded`, there is no `machine`, `subject` is the task and `data`
carries `lens`, `round`, `outcome` (`PASS` or `CHANGES`) and an optional `reason`. A verdict missing any of the three,
or one with another outcome, is refused. It lands on the `task:verdicts` stream with the producer as its `source`.

A CI producer opens an incident the same way: `type` is `IncidentOpen`, there is no `machine` or `subject`, and `data`
carries the `situation` to open. Only a situation `[bridge.situations.<name>]` names opens one, as the incident of the
type and scope it declares, keyed by the situation's name; any other answers 400 and opens nothing. The task actor makes
the open, so a 201 means the request is kept.

A session's link ask is one too: `type` is `link-requested`, there is no `machine` and `data` carries `task`, `role`, exactly
one of `ref` and `url`, `session` and `harness`; one with no `task` is refused. It lands on the `task:link-requests` stream
with the CloudEvent id as its `request`, for the task actor to answer.

Answers 201, 400 (the entry is wrong), 401 (no known token), 403 (a machine, actor or source the producer may not
use), 413 (`data` over the cap) or 503 (the log did not take an entry; every entry carries a stable id, so the sender
posts the batch again and the log keeps each entry once).
"""

import json
import logging
import time
from collections.abc import Callable, Mapping
from importlib import import_module
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from starpulse.board.model.adapter_types import module_name
from starpulse.contracts.adapters import CloudEvent, VerdictEvent
from starpulse.event_log import incident_requests, link_events, verdict_events
from starpulse.event_log.events import STREAM
from starpulse.runs.adapters.inbound.ingest import run_event, token_owner
from starpulse.runs.model import run_events
from starpulse.runs.model.config import MAX_BATCH

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.event_log import EventLog
    from starpulse.event_log.incident_scope import Situation
    from starpulse.runs.model.config import Producer

#: The structured and batch content types the ingest takes.
SINGLE = "application/cloudevents+json"
BATCH = "application/cloudevents-batch+json"
#: The largest `data` object accepted, as JSON text: a machine event carries a pointer, not a payload.
MAX_DATA = 8 * 1024

logger = logging.getLogger(__name__)


class _Refused(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status


def _reason(invalid: ValidationError) -> str:
    """Each field a model refused, as `field: why`."""
    return "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in invalid.errors())


class CloudEventsIngest:
    """Answers one ingest call: `(authorization, content type, body)` to `(status, JSON body)`.

    `machines` are the machines the page draws (the feed's); `tokens` hold each producer's token by producer name."""

    def __init__(
        self,
        producers: Mapping[str, Producer],
        tokens: Mapping[str, str],
        log: EventLog,
        machines: Mapping[str, dict],
        clock: Callable[[], float] = time.time,
        placed: Callable[[str, str, int], None] | None = None,
        situations: Mapping[str, Situation] | None = None,
    ) -> None:
        self._producers, self._tokens, self._log, self._machines, self._clock = (
            producers,
            dict(tokens),
            log,
            machines,
            clock,
        )
        self._placed = placed
        self._situations = situations or {}

    def owner(self, authorization: str | None) -> str | None:
        """The producer the bearer token belongs to, or None."""
        return token_owner(self._tokens, authorization)

    def __call__(self, authorization: str | None, content_type: str | None, raw: bytes) -> tuple[int, dict[str, Any]]:
        if (name := self.owner(authorization)) is None:
            return 401, {"error": "a valid producer token is required: Authorization: Bearer <token>"}
        media = (content_type or "").partition(";")[0].strip().lower()
        if media not in (SINGLE, BATCH):
            return 400, {"error": f"Content-Type must be {SINGLE} or {BATCH}"}
        try:
            body = json.loads(raw)
        except ValueError:
            return 400, {"error": "the body is not JSON"}
        sent = body if media == BATCH else [body]
        if not (isinstance(sent, list) and 0 < len(sent) <= MAX_BATCH):
            return 400, {"error": f"a batch is a JSON array of 1 to {MAX_BATCH} events"}
        return self.write(name, sent)

    def write(self, name: str, sent: list[Any], max_data: int = MAX_DATA) -> tuple[int, dict[str, Any]]:
        """Check every event of `sent` as producer `name`, then append them all, or refuse and append none.

        `max_data` is the cap on one event's `data`: a receiver that carries a whole payload in-process raises it."""
        try:
            entries = [self._entry(self._producers[name], event, max_data) for event in sent]
        except _Refused as refused:
            return refused.status, {"error": str(refused)}
        for stream, event_id, fields in entries:
            if stream == incident_requests.REQUESTED:
                try:
                    incident_requests.request(self._log, event_id, fields)
                except Exception:
                    logger.warning("CloudEventsIngest: the incident request %s was not kept", event_id, exc_info=True)
                    return 503, {"error": "the event log did not take the event; send it again"}
                continue
            cursor = self._log.publish(stream, fields, event_id=event_id)
            if cursor is None:
                return 503, {"error": "the event log did not take the event; send it again"}
            if stream == STREAM and self._placed is not None:
                self._place(fields, cursor)
        if any(stream == run_events.STREAM for stream, _, _ in entries):
            self._log.publish(run_events.RESYNC, {"instance": name})
        return 201, {"accepted": True}

    def _place(self, fields: dict[str, Any], cursor: int) -> None:
        """Place the entry on its machine row now; a failure leaves it to the machine fold, which places it from the log."""
        try:
            self._placed(fields["machine"], fields.get("task") or fields["run"], cursor)
        except Exception:
            logger.warning("CloudEventsIngest: placing %s left to the fold", fields["event_id"], exc_info=True)

    def _entry(self, producer: Producer, event: object, max_data: int = MAX_DATA) -> tuple[str, str, dict[str, Any]]:
        """The stream, event id and fields one CloudEvent appends, or `_Refused` with the reason."""
        if not isinstance(event, dict):
            raise _Refused(400, "an event is a JSON object")
        try:
            parsed = CloudEvent.model_validate(event)
        except ValidationError as invalid:
            raise _Refused(400, _reason(invalid)) from None
        if parsed.source != producer.name:
            raise _Refused(403, f"source must be the producer's own name, {producer.name}")
        if parsed.data is not None and len(json.dumps(parsed.data)) > max_data:
            raise _Refused(413, f"data is at most {max_data} bytes")
        if parsed.machine is None and parsed.type in run_events.EVENTS:
            return run_events.STREAM, f"{producer.name}/{parsed.id}", self._run_entry(producer, parsed)
        if parsed.machine is None and parsed.type == verdict_events.EVENT:
            return verdict_events.STREAM, f"{producer.name}/{parsed.id}", self._verdict_entry(producer, parsed)
        if parsed.machine is None and parsed.type == incident_requests.EVENT:
            source, row = self._incident_entry(producer, parsed)
            return incident_requests.REQUESTED, source, row
        if parsed.machine is None and parsed.type == link_events.EVENT:
            return link_events.STREAM, f"{producer.name}/{parsed.id}", self._link_entry(producer, parsed)
        fields = self._machine_entry(producer, parsed)
        return STREAM, fields["event_id"], fields

    def _at(self, event: CloudEvent) -> float:
        return self._clock() if event.time is None else event.time.timestamp()

    def _run_entry(self, producer: Producer, event: CloudEvent) -> dict[str, Any]:
        """The `runs:events` fields of a Step event; the producer is the run's `instance` unless it is `local`."""
        data = event.data
        if data is None or event.subject is None:
            raise _Refused(
                400, "a run event carries a subject and data: workflow, status and, for a step, step and depends"
            )
        if producer.adapter is not None and isinstance(data.get("status"), str):
            try:
                data = {**data, "status": import_module(module_name(producer.adapter)).status_of(data["status"])}
            except ValueError as unmapped:
                raise _Refused(400, str(unmapped)) from None
        if isinstance(fault := run_event({**data, "event": event.type, "run_id": event.subject}), str):
            raise _Refused(400, fault)
        return run_events.entry(
            event.type,
            data["workflow"],
            event.subject,
            data["status"],
            now=self._at(event),
            step=data.get("step"),
            depends=data.get("depends"),
            instance=producer.name,
        )

    def _verdict_entry(self, producer: Producer, event: CloudEvent) -> dict[str, Any]:
        """The `task:verdicts` fields of a verdict: a lens's `outcome` for the task in `round`."""
        data = event.data
        if data is None or event.subject is None:
            raise _Refused(400, "a verdict carries a subject (the task) and data: lens, round, outcome and reason")
        fields = verdict_events.entry(
            event.subject,
            data.get("lens"),
            data.get("round"),
            data.get("outcome"),
            data.get("reason", ""),
            self._at(event),
            producer.name,
        )
        try:
            VerdictEvent.model_validate(fields)
        except ValidationError as invalid:
            raise _Refused(400, _reason(invalid)) from None
        return fields

    def _incident_entry(self, producer: Producer, event: CloudEvent) -> tuple[str, dict[str, Any]]:
        """The incident source and request row of an incident open for a configured situation."""
        name = (event.data or {}).get("situation")
        if not isinstance(name, str) or (situation := self._situations.get(name)) is None:
            raise _Refused(
                400,
                f"data.situation {name!r} is not one `[bridge.situations]` names: {', '.join(self._situations) or 'none'}",
            )
        reach = situation.reach
        return f"incident.{situation.type}.{name}", {
            "type": situation.type,
            "key": name,
            "owner": "",
            "finder": producer.name,
            **({"kinds": list(reach.kinds), "areas": list(reach.areas)} if reach else {}),
        }

    def _link_entry(self, producer: Producer, event: CloudEvent) -> dict[str, Any]:
        """The `task:link-requests` fields of a link ask: the task actor answers a fault in the rest with a refusal."""
        data = event.data or {}
        if not isinstance(data.get("task"), str) or not data["task"]:
            raise _Refused(400, "a link ask carries data with the task it links")
        return link_events.entry(event.id, data, self._at(event), producer.name)

    def _machine_entry(self, producer: Producer, event: CloudEvent) -> dict[str, Any]:
        """The `machine:events` fields of one machine CloudEvent."""
        if event.machine is None or event.actor is None:
            raise _Refused(400, "a machine event names its machine and actor")
        if event.machine not in producer.machines:
            raise _Refused(403, f"producer {producer.name} may not write machine {event.machine}")
        if event.actor not in producer.actors:
            raise _Refused(403, f"producer {producer.name} may not write as {event.actor}")
        self._declared(event.machine, event.type, event.actor)
        if (event.subject is None) == (event.run is None):
            raise _Refused(400, "key an event by exactly one of subject (a task) and run")
        return {
            "event_id": f"{producer.name}/{event.id}",
            "machine": event.machine,
            "event": event.type,
            **({"task": event.subject} if event.subject is not None else {"run": event.run}),
            "actor": event.actor,
            "time": self._at(event),
            "source": producer.name,
            **({"data": event.data} if event.data is not None else {}),
        }

    def _declared(self, machine: str, name: str, actor: str) -> None:
        """Refuse an event the machine does not declare and an actor outside its writers; none declared allows any."""
        drawn = self._machines.get(machine)
        if drawn is None or machine == "board":
            raise _Refused(400, f"machine {machine} is not one this server draws events for")
        if name not in {t["event"] for t in drawn["transitions"]}:
            raise _Refused(400, f"machine {machine} declares no event {name}")
        writers = [w["actor"] for w in drawn.get("writers", {}).get(name, [])]
        if writers and actor not in writers:
            raise _Refused(400, f"{actor} is not a writer of {machine} {name}; its writers are {', '.join(writers)}")
