"""Feed writes: its pulls and the lanes a board write records."""

import contextlib
import threading
import time
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

from starpulse.board.model import lane_writes, write_steps
from starpulse.event_log.database.pinned import after_write
from starpulse.event_log.log import lane_events

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from sqlalchemy import Connection

    from starpulse.board.model.writes import Written
    from starpulse.contracts.events.adapter_records import TaskKeys
    from starpulse.event_log.log.event_log import EventLog
    from starpulse.event_log.readmodel.read_model import ReadModel
    from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.board.model.feed.shared import LaneRecorder, logger


class RecordsMixin:
    _keys: TaskKeys | None
    _roles: StateRoles
    _read_model: ReadModel

    @property
    def keys(self) -> TaskKeys | None:
        """The task keys the feed was built with, or None when it takes every key."""
        return self._keys

    def pulls(self) -> dict[str, list[dict]]:
        """Each task's pull request state as `set_pulls` last took it."""
        with self._lock:
            return dict(self._pulls)

    def pull_answers(self) -> dict:
        """What the pull request reader last handed `set_pulls`, as saved; empty when nothing was."""
        with self._lock:
            return dict(self._pull_answers)

    def record_lanes(self, lanes: LaneRecorder, log: EventLog | None = None) -> None:
        """Keep each lane a board write puts a task in (`record_written`) in `lanes` (`HistoryStore.record_lane`), and
        with a `log`, append the change as a `lane_events` entry under the same event id once `lanes` has written it.
        The event id names the task, the lane and when it entered it, so a replay of a change the history holds
        repeats nothing."""
        self._lanes = lanes
        self._lane_log = log

    def lane_records(self) -> tuple[bool, bool]:
        """Whether a board write records the lane it puts a task in, and whether it logs a `lane_events` entry of it."""
        return self._lanes is not None, self._lane_log is not None

    def lane_recorder(self) -> LaneRecorder | None:
        """Where `record_lanes` keeps each lane change, None before it."""
        return self._lanes

    def lanes_committed(self) -> None:
        """Wake the readers of the lane log after another process recorded a lane in the store."""
        if self._lane_log is not None:
            self._lane_log.committed()

    def alias(self, alias: str, task: str) -> None:
        """Answer `alias` with the task `task`: the read model holds no aliases."""
        self._aliases[alias] = task

    def recording_of(self, task_id: str) -> threading.RLock:
        """The lock one task's write holds from the board's write to the record of its lane, so a write of the same task,
        the task actor's included, waits for it and a write of any other task does not. An alias shares its task's lock."""
        return self._recording_of.setdefault(
            self._keys.canonical(task_id) if self._keys else task_id, threading.RLock()
        )

    def record_written(self, task_id: str, lane: str, at: float, who: tuple[str, str, str]) -> None:
        """Record the lane a board write put `task_id` in at `at`, naming `who` (actor, session, harness), in the history
        and with a log as its `lane_events` entry, in one transaction (`LaneRecorder`). The caller holds
        `recording_of(task_id)` from the write. A history that cannot be written is logged."""
        if self._lanes is None:
            return
        try:
            kind = "" if self._lane_log is None else str((self._read_model.task(task_id) or {}).get("type") or "")
            if self._lane_change(task_id, lane, at, who, kind)(None):
                self._lane_log.committed()
        except Exception as exc:  # the history is down; the task is placed and its change recorded then
            logger.warning("StarPulse: cannot record the lane change of %s: %s", task_id, exc)

    @contextlib.contextmanager
    def recording_moves(self, who: tuple[str, str, str]) -> Iterator[set[tuple[str, str]]]:
        """Record each move, create and archive a write inside appends to a Task's History in that append's transaction, naming `who`, so
        the move and its lane row land together: a process that ends before `record_written` still left the row.
        Yields the `(task, lane)` of each move so recorded, which `record_written` then has no need to record again."""
        recorded: set[tuple[str, str]] = set()
        if self._lanes is None:
            yield recorded
            return
        logged: list[bool] = []

        def recorder(task_id: str, lane: str, at: float, kind: str) -> Callable[[Connection], bool]:
            change = self._lane_change(task_id, lane, at, who, kind)

            def record(connection: Connection) -> bool:
                logged.append(change(connection))
                recorded.add(self._lane_key(task_id, lane))
                return logged[-1]

            return record

        with lane_writes.recording(recorder):
            yield recorded
        if any(logged):
            after_write(self._lane_log.committed)

    def _lane_key(self, task_id: str, lane: str) -> tuple[str, str]:
        return (self._keys.canonical(task_id) if self._keys else task_id), self._roles.key_of(lane) or lane

    def _lane_change(
        self, task_id: str, lane: str, at: float, who: tuple[str, str, str], kind: str
    ) -> Callable[[Connection | None], bool]:
        """The record of `task_id`'s move to `lane` at `at` by `who`, run in a connection's transaction or its own; True
        when it logged a `lane_events` entry."""
        task_id, lane = self._lane_key(task_id, lane)
        event = None if self._lane_log is None else lane_events.change(task_id, lane, at, *who, kind=kind)
        lanes = self._lanes

        def record(connection: Connection | None) -> bool:
            return (
                bool(lanes.record_lane(f"{task_id}@{lane}@{at}", task_id, lane, at, event=event, connection=connection))
                and event is not None
            )

        return record

    def record_write(self, task: str | None, who: tuple[str, str, str], write: Callable[[], Written]) -> Written:
        """Run `write` of `task` (None: the task the write makes, named by its output) holding the task's `recording_of`,
        so the task actor's write of the same task waits for it and no other write does, and record the lane it put the
        task in with `record_written`: a write refused, or one that moves no lane, records nothing. A create holds no lock:
        its id is new, and the creator's own lock orders the ids."""
        with self.recording_of(task) if task else contextlib.nullcontext():
            write_steps.step("feed")
            with self.recording_moves(who) as recorded:
                written = write()
            write_steps.step("announce")
            moved = task or written.output
            if written.ok and written.lane and self._lane_key(moved, written.lane) not in recorded:
                self.record_written(moved, written.lane, written.at or time.time(), who)
                write_steps.step("record")
        return written
