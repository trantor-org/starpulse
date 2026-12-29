"""The adapters `starpulse.testing` runs, built here for it, as only the runtime imports another context's adapters."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from starpulse.actor.adapters.inbound.task_actor import TaskActor, guards_of, moves_of
from starpulse.board import NativeBoard
from starpulse.board.adapters.lane_requests import LaneRequests
from starpulse.board.adapters.task_files import import_task_files
from starpulse.board.model.board_feed import BoardFeed
from starpulse.bridge.subjects.last_event import last_event_is
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions.dispatched import started
from starpulse.runs.adapters.inbound.cloudevents import CloudEventsIngest
from starpulse.runs.adapters.inbound.ingest import tokens
from starpulse.runs.adapters.outbound import woodpecker
from starpulse.runs.model.config import Producer
from starpulse.runs.ports.intake import EventIntake
from starpulse.runtime.workers.delivery_wiring import archiving, github_pulls

__all__ = ["import_board", "observe_pipeline", "run_events", "task_actor"]


def import_board(board: NativeBoard, log: EventLog) -> None:
    """Write each task file of `board` to the store of `log`."""
    import_task_files(Path(board.source), log.engine)


def task_actor(board: NativeBoard, feed: BoardFeed, log: EventLog, **ports: Any) -> TaskActor:
    """The task actor of `board` as the server wires it, not started; `ports` are its session keyword arguments."""
    edit, judged = archiving(board, feed.roles)
    return TaskActor(
        feed,
        github_pulls(log),
        edit,
        board.waits,
        moves_of(feed.machines["board"]),
        judged,
        latest=lambda subject, since: last_event_is(log.engine, subject, since),
        started=lambda task: started(log.engine, task),
        read=board.read,
        requests=LaneRequests(log.engine),
        memories=feed.actor_memories,
        guards=guards_of(feed.machines["board"]),
        **ports,
    )


def run_events(
    producers: Sequence[Producer], environ: Mapping[str, str], log: EventLog, machines: Mapping[str, dict]
) -> EventIntake:
    """The server's ingest of the events of `producers`, each signed in with the token `environ` holds for it."""
    return CloudEventsIngest({p.name: p for p in producers}, tokens(producers, environ), log, machines)


def observe_pipeline(log: EventLog, repository: str, pipeline: Mapping[str, Any]) -> None:
    """Log the Woodpecker `pipeline` of `repository` as the runs adapter does when it observes one."""
    woodpecker.Stream(f"http://ci.invalid/{repository}", log, lambda: None).handle(repository, dict(pipeline))
