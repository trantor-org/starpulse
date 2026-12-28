"""The board:lanes stream contract: one entry per task lane change.

A board write that moves a task records the change when it is written, under the request's actor
(`HistoryStore.record_lane`, one transaction, which a native move shares with its History append); `BoardFeed` records the change of any other placement (a file edited by
hand, a board adapter whose writer does not say the lane it set) as `external`. Both use the
`<task>@<lane>@<entered>` event id, and a lane the history already holds is no change, so the log and the history
agree on one entry per change.
An entry carries `task`, `lane` (the Board machine state id) and `time` (epoch seconds when the task entered the lane),
the task's facets `team`, `milestone` and `labels` (absent when empty; a change recorded at write time carries none),
`actor` (`operator`, `agent`, `anonymous`, `<instance>/<workflow>`,
`starpulse/task-actor` or `external`), with the `session`, `harness` and task `type` the write named. It never carries a title, a
description or a holder.
"""

import logging
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from starpulse.event_log.wakes.wake import StopEvent

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from starpulse.contracts import BoardTask
    from starpulse.event_log.log.event_log import Entry, EventLog

STREAM = "board:lanes"
#: The actor of a change no write of the server recorded: the feed placed a lane nobody wrote through it.
EXTERNAL_ACTOR = "external"
_QUIET: ContextVar[bool] = ContextVar("quiet_lane_change", default=False)


@contextmanager
def quieted() -> Generator[None]:
    """Mark each entry `change` makes inside as a move no session holding the task is notified of."""
    token = _QUIET.set(True)
    try:
        yield
    finally:
        _QUIET.reset(token)


def entry(task: BoardTask, at: float, actor: str = "", session: str = "", harness: str = "") -> dict[str, Any]:
    """The entry's fields for `task` entering its lane at epoch `at`; a facet, actor, session or harness it
    lacks is absent."""
    fields: dict[str, Any] = {"task": task.id, "lane": task.lane, "time": at}
    if task.team:
        fields["team"] = task.team
    if task.milestone:
        fields["milestone"] = task.milestone
    if task.labels:
        fields["labels"] = list(task.labels)
    fields.update(
        {name: value for name, value in (("actor", actor), ("session", session), ("harness", harness)) if value}
    )
    return fields


def change(
    task: str, lane: str, at: float, actor: str = "", session: str = "", harness: str = "", kind: str = ""
) -> dict[str, Any]:
    """The fields of a lane entry of only the task, the lane, the time and the `actor`, `session`, `harness` and task
    type (`kind`) where given, and `quiet` inside `quieted`."""
    named = {"actor": actor, "session": session, "harness": harness, "type": kind, "quiet": _QUIET.get()}
    return {"task": task, "lane": lane, "time": at, **{name: value for name, value in named.items() if value}}


def append(log: EventLog, event_id: str, task: str, lane: str, at: float, actor: str = "") -> int | None:
    """Append a lane entry of only the task, the lane, the time and the `actor` where given to `log` under `event_id`,
    fail-open."""
    return log.publish(STREAM, change(task, lane, at, actor), event_id=event_id)


def _follow(log: EventLog, handle: Callable[[Entry], None], name: str, stop: StopEvent) -> threading.Thread:

    thread = threading.Thread(
        target=log.read(name, [STREAM], live=True).run, args=(handle, stop), name=name, daemon=True
    )
    thread.start()
    return thread
