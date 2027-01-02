"""The `task_state_changes` rows of the task writes this process makes, by the Rust rule the store's writer runs too:
each read from the task's stored row before a save and after it, in the saving transaction."""

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager

import _starpulse_events
from sqlalchemy import Connection

from starpulse.event_log.readmodel.fold import Row
from starpulse.event_log.store import StoredEvent


@contextmanager
def recording(
    db: Connection, held: Mapping[str, tuple[Row | None, int]], appended: Sequence[StoredEvent]
) -> Generator[None]:
    """Append the rows of what the block's save of `held`, the rows folded from `appended`, changes of each task's state,
    freeze, ask and archive."""
    saved = [(row["uuid"] or stream, stream) for stream, (row, _) in held.items() if row is not None]
    before = [_starpulse_events.standing(db, uuid) for uuid, _ in saved]
    yield
    for (uuid, stream), was in zip(saved, before, strict=True):
        events = [event for event in appended if event.subject_id == stream]
        if events:
            kinds = [event.type for event in events]
            _starpulse_events.record_changes(db, uuid, was, events[-1].actor, events[-1].by, kinds)
