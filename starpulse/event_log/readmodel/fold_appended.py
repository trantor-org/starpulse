"""A Task's row, folded in the transaction that writes its Events."""

from collections.abc import Sequence

from sqlalchemy import Connection

from starpulse.event_log.readmodel import rows, state_changes
from starpulse.event_log.readmodel.fold import Row, fold_into
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.store import StoredEvent
from starpulse.event_log.store.board_tables import TASK_MACHINE
from starpulse.event_log.store.state_rows import state_index


def fold_appended(db: Connection, appended: Sequence[StoredEvent]) -> None:
    """Fold `appended`, new Events of Tasks, onto their rows and save them in `db`: what a write that is no task command
    (an import, a state remap) leaves for the board to read. A row remembers the position it folded to, so an Event it
    holds is skipped."""
    held: dict[str, tuple[Row | None, int]] = {}
    listed = fold_into(
        appended,
        held,
        lambda task: rows.load_at(db, task, with_comments=False),
        states=state_index(db, TASK_MACHINE),
    )
    with state_changes.recording(db, held, appended):
        rows.save_all(db, held, replaced=listed)
        session_tasks.recorded(db, appended)
