"""The `Ingest` of an event this process posts to its own event log, with no HTTP hop."""

from typing import Any

from starpulse.event_log.log import events
from starpulse.event_log.log.event_log import EventLog
from starpulse.runs.adapters.inbound.cloudevents import CloudEventsIngest
from starpulse.runs.model.config import Producer

__all__ = ["LogIngest"]


class LogIngest:
    """The log takes the event, and answers 0 when it refuses."""

    def __init__(self, log: EventLog) -> None:
        self._log = log

    def post(self, event: dict[str, Any]) -> int:
        if "machine" not in event:  # a `workflow_run` delivery's run event, checked and appended as the ingest does one
            source = event["source"]
            runs = CloudEventsIngest({source: Producer(source, "", ())}, {}, self._log, {})
            return runs.write(source, [event])[0]
        cursor = events.publish(
            event["machine"],
            event["type"],
            actor=event["actor"],
            task=event["subject"],
            event_id=event["id"],
            data=event["data"],
            log=self._log,
        )
        return 0 if cursor is None else 201
