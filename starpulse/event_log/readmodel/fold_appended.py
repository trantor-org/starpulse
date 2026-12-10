"""A Task's row, folded in the transaction that appends its Events."""

from collections.abc import Sequence

from sqlalchemy import Connection

from starpulse.event_log.readmodel import rows
from starpulse.event_log.readmodel.fold import Row, fold_into
from starpulse.event_log.store import StoredEvent
from starpulse.event_log.store.board_tables import TASK_MACHINE
from starpulse.event_log.store.event_store import EventStore
from starpulse.event_log.store.state_rows import state_index


def fold_appended(db: Connection, appended: Sequence[StoredEvent]) -> None:
    """Fold `appended`, new Events of Task streams, onto their rows and save them in `db`: what an append that is no task
    command (an import, a state remap, a migration step) leaves for the board to read. A row remembers the position it
    folded to, so an Event it holds is skipped."""
    held: dict[str, tuple[Row | None, int]] = {}
    keys = EventStore.keys_of(db, {event.subject_id for event in appended})
    listed = fold_into(
        appended,
        held,
        lambda task: rows.load_at(db, task, with_comments=False),
        keys,
        states=state_index(db, TASK_MACHINE),
    )
    rows.save_all(db, held, replaced=listed)
