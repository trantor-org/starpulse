"""The CloudEvents ingest: the one public write path for a machine event.

A producer sends one CloudEvents 1.0 structured JSON event (`application/cloudevents+json`) or a JSON array of them
(`application/cloudevents-batch+json`) with `Authorization: Bearer <token>`:

    {"specversion": "1.0", "id": "e1", "source": "ci-bot", "type": "WORKTREE_READY", "subject": "PROJ-1",
     "time": "2026-10-18T22:00:00Z", "machine": "in-progress", "actor": "ci", "data": {"sha": "abc"}}

`id` is the event id, `source` the producer (its `[[producers]]` name), `type` the machine's event, `subject` the task
it moved, or the extension `run` the run it moved: exactly one of the two. `machine` and `actor` are extensions;
`time` and `data` (a JSON object under `MAX_DATA`) are optional. Each token belongs to one producer, which writes only
its own machines and actors. A batch is checked whole before any entry is appended, so a refused entry writes none. A 503 is not checked ahead: entries before the one the log refused stay committed.

The producer's row and each machine's events are its declaration: an event outside it (a machine the row lacks, a type the
machine or the ingest lacks) is refused and counted on `starpulse_sieve_events_total`. A `data` field no declaration names
is dropped (`starpulse.intake.stored` for a machine event, the entry's own record for the rest).

A run's Step event rides the same ingest: `type` is `StepStarted` or `StepFinished`, there is no `machine`, `subject`
is the run id and `data` carries `workflow`, `status` and, for a step's entry, `step` and `depends`, and may carry `task`, `pr`,
`commit`, `attempt`, `failure`, `url`, `raw`, `params` and, for a step, `startedAt`. A workflow's own facts are `WorkflowDeclared` and
`WorkflowChanged` events: `subject` is the workflow and `data` its `workflow` and any of `schedule`, `pool`, `startUrl` and
`rerun`. Each lands on the runs stream under the producer's name as its `instance`, and in the Run History in the same
transaction (`run_history.record`), so a store that takes either takes neither and the post answers 503. A producer needs no
machines to post it.

A qa lens's verdict does too: `type` is `VerdictRecorded`, there is no `machine`, `subject` is the task and `data`
carries `lens`, `round`, `outcome` (`PASS` or `CHANGES`) and an optional `reason`. A verdict missing any of the three,
or one with another outcome, is refused. It lands on the `task:verdicts` stream with the producer as its `source`.

A session's link ask is one too: `type` is `link-requested`, there is no `machine` and `data` carries `task`, `role`, exactly
one of `ref` and `url`, `session` and `harness`; one with no `task` is refused. It lands on the `task:link-requests` stream
with the CloudEvent id as its `request`, for the task actor to answer.

A hand-started session's start intent is one too: `type` is `start-requested`, there is no `machine` and `data` carries the `task`
and the `session` that starts it; one missing either is refused. It lands on the `task:intents` stream the same way.

So is the signal that a task's session looks ready to end: `type` is `session-end-requested`, there is no `machine` and
`data` carries the `task`, `idle` and, once the operator wrote to the session, `operator_at`; one that does not fit
`SessionEndRequest` is a 422. It lands on the `task:session-ends` stream the same way.

Answers 201, 400 (the entry is wrong), 401 (no known token), 403 (a machine, actor or source the producer may not
use), 413 (`data` over the cap) or 503 (the log did not take an entry; every entry carries a stable id, so the sender
posts the batch again and the log keeps each entry once).
"""

import json
import time
from collections.abc import Callable, Mapping
from importlib import import_module
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from starpulse.board.model import write_steps
from starpulse.board.model.adapter_types import module_name
from starpulse.contracts.adapters import CloudEvent, LinkRequest, SessionEndRequest, StartIntent, VerdictEvent
from starpulse.contracts.refusals import InvalidBody
from starpulse.event_log import link_events, session_end_requests, start_intents, verdict_events
from starpulse.event_log.events import STREAM
from starpulse.history.adapters.outbound import sieve
from starpulse.intake.declaration import Kept, project
from starpulse.intake.stored import FIELDS, SHARED
from starpulse.runs.adapters.inbound.ingest import run_event, run_facts, token_owner, workflow_facts
from starpulse.runs.adapters.outbound import run_history
from starpulse.runs.model import run_events
from starpulse.runs.model.config import MAX_BATCH

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.event_log import EventLog
    from starpulse.runs.model.config import Producer

#: The structured and batch content types the ingest takes.
SINGLE = "application/cloudevents+json"
BATCH = "application/cloudevents-batch+json"

#: The largest `data` object accepted, as JSON text: a machine event carries a pointer, not a payload.
MAX_DATA = 8 * 1024


class _Refused(Exception):
    def __init__(self, status: int, reason: str | InvalidBody) -> None:
        super().__init__(status)
        self.status = status
        self.body = (
            {"error": reason} if isinstance(reason, str) else reason.model_dump(by_alias=True, exclude_unset=True)
        )


def _undeclared(producer: Producer, status: int, reason: str) -> _Refused:
    """The refusal of an event `producer` did not declare, counted."""
    sieve.count(producer.name, "undeclared", sieve.DROPPED)
    return _Refused(status, reason)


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
        stored: Mapping[str, Kept] = FIELDS,
    ) -> None:
        self._producers, self._tokens, self._log, self._machines, self._clock = (
            producers,
            dict(tokens),
            log,
            machines,
            clock,
        )
        self._stored = stored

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
            return refused.status, refused.body
        write_steps.step("check")
        for stream, event_id, fields in entries:
            kept = (
                run_history.record(self._log, event_id, fields)
                if stream == run_events.STREAM
                else self._log.publish(stream, fields, event_id=event_id) is not None
            )
            if not kept:
                return 503, {"error": "the event log did not take the event; send it again"}
        if (stream := self._log.stream) is not None and any(s == run_events.STREAM for s, _, _ in entries):
            stream.signal(
                run_events.resync_topic(name)
            )  # the instance's follower lists its source again, in any process
        write_steps.step("publish")
        return 201, {"accepted": True}

    def _entry(self, producer: Producer, event: object, max_data: int = MAX_DATA) -> tuple[str, str, dict[str, Any]]:
        """The stream, event id and fields one CloudEvent appends, or `_Refused` with the reason."""
        if not isinstance(event, dict):
            raise _Refused(400, "an event is a JSON object")
        try:
            parsed = CloudEvent.model_validate(event)
        except ValidationError as invalid:
            raise _Refused(422, InvalidBody.of(invalid)) from None
        if parsed.source != producer.name:
            raise _Refused(403, f"source must be the producer's own name, {producer.name}")
        if parsed.data is not None and len(json.dumps(parsed.data)) > max_data:
            raise _Refused(413, f"data is at most {max_data} bytes")
        if parsed.machine is None and parsed.type in (*run_events.EVENTS, *run_events.WORKFLOW_EVENTS):
            return run_events.STREAM, f"{producer.name}/{parsed.id}", self._run_entry(producer, parsed)
        if parsed.machine is None and parsed.type == verdict_events.EVENT:
            return verdict_events.STREAM, f"{producer.name}/{parsed.id}", self._verdict_entry(producer, parsed)
        if parsed.machine is None and parsed.type in (link_events.EVENT, link_events.UNREQUESTED):
            return link_events.STREAM, f"{producer.name}/{parsed.id}", self._link_entry(producer, parsed)
        if parsed.machine is None and parsed.type == start_intents.EVENT:
            return start_intents.STREAM, f"{producer.name}/{parsed.id}", self._start_entry(producer, parsed)
        if parsed.machine is None and parsed.type == session_end_requests.EVENT:
            return (
                session_end_requests.STREAM,
                f"{producer.name}/{parsed.id}",
                self._session_end_entry(producer, parsed),
            )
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
        if event.type in run_events.WORKFLOW_EVENTS:
            if not (isinstance(data.get("workflow"), str) and data["workflow"]):
                raise _Refused(400, "workflow must be non-empty text")
            if isinstance(facts := workflow_facts(data), str):
                raise _Refused(400, facts)
            return run_events.entry(
                event.type, data["workflow"], None, None, now=self._at(event), instance=producer.name, facts=facts
            )
        if isinstance(fault := run_event({**data, "event": event.type, "run_id": event.subject}), str):
            raise _Refused(400, fault)
        if isinstance(facts := run_facts(data), str):
            raise _Refused(400, facts)
        return run_events.entry(
            event.type,
            data["workflow"],
            event.subject,
            data["status"],
            now=self._at(event),
            step=data.get("step"),
            depends=data.get("depends"),
            instance=producer.name,
            facts=facts,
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
            raise _Refused(422, InvalidBody.of(invalid)) from None
        return fields

    def _link_entry(self, producer: Producer, event: CloudEvent) -> dict[str, Any]:
        """The `task:link-requests` fields of a link or link removal ask: the task actor answers a fault in the rest with a refusal."""
        data = project(event.data or {}, LinkRequest.model_fields)
        if not isinstance(data.get("task"), str) or not data["task"]:
            raise _Refused(400, "a link ask carries data with the task it links")
        return link_events.entry(event.id, data, self._at(event), producer.name, event.type)

    def _start_entry(self, producer: Producer, event: CloudEvent) -> dict[str, Any]:
        """The `task:intents` fields of a start intent, which names the task and the session that starts it."""
        data = project(event.data or {}, StartIntent.model_fields)
        if not all(isinstance(data.get(key), str) and data[key] for key in ("task", "session")):
            raise _Refused(400, "a start intent carries data with the task and the session that starts it")
        return start_intents.entry(event.id, data, self._at(event), producer.name)

    def _session_end_entry(self, producer: Producer, event: CloudEvent) -> dict[str, Any]:
        """The `task:session-ends` fields of a session-end signal."""
        data = project(event.data or {}, SessionEndRequest.model_fields)
        fields = {**data, "request": event.id, "time": self._at(event), "source": producer.name}
        try:
            SessionEndRequest.model_validate(fields)
        except ValidationError as invalid:
            raise _Refused(422, InvalidBody.of(invalid)) from None
        return fields

    def _machine_entry(self, producer: Producer, event: CloudEvent) -> dict[str, Any]:
        """The `machine:events` fields of one machine CloudEvent."""
        if event.machine is None or event.actor is None:
            refusal = "a machine event names its machine and actor"
            raise _undeclared(producer, 400, refusal) if event.machine is None else _Refused(400, refusal)
        machine = event.machine
        if machine not in producer.machines:
            raise _undeclared(producer, 403, f"producer {producer.name} may not write machine {machine}")
        if event.actor not in producer.actors:
            raise _Refused(403, f"producer {producer.name} may not write as {event.actor}")
        self._declared(producer, machine, event.type, event.actor)
        if (event.subject is None) == (event.run is None):
            raise _Refused(400, "key an event by exactly one of subject (a task) and run")
        data = project(event.data or {}, {*self._stored.get(machine, SHARED), *self._guarded(machine)})
        return {
            "event_id": f"{producer.name}/{event.id}",
            "machine": machine,
            "event": event.type,
            **({"task": event.subject} if event.subject is not None else {"run": event.run}),
            "actor": event.actor,
            "time": self._at(event),
            "source": producer.name,
            **({"data": data} if data else {}),
        }

    def _guarded(self, machine: str) -> set[str]:
        """The `data` fields `machine`'s guards read, which its file so declares."""
        guards = (t.get("guard", {}) for t in self._machines[machine]["transitions"])
        return {field for guard in guards for fields in guard.values() if fields for field in fields}

    def _declared(self, producer: Producer, machine: str, name: str, actor: str) -> None:
        """Refuse an event the machine does not declare and an actor outside its writers; none declared allows any."""
        drawn = self._machines.get(machine)
        if drawn is None or machine == "board":
            raise _undeclared(producer, 400, f"machine {machine} is not one this server draws events for")
        if name not in {t["event"] for t in drawn["transitions"]}:
            raise _undeclared(producer, 400, f"machine {machine} declares no event {name}")
        writers = [w["actor"] for w in drawn.get("writers", {}).get(name, [])]
        if writers and actor not in writers:
            raise _Refused(400, f"{actor} is not a writer of {machine} {name}; its writers are {', '.join(writers)}")
