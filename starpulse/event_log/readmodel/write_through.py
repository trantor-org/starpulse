"""A task command's row: written in the transaction that appends the command's Events, from the row it loaded, not a replay."""

from collections.abc import Sequence
from copy import deepcopy

from sqlalchemy import Connection

from starpulse.event_log.readmodel import rows, state_changes
from starpulse.event_log.readmodel.fold import Row, fold_into, note
from starpulse.event_log.store import StoredEvent
from starpulse.event_log.store.board_tables import TASK_MACHINE
from starpulse.event_log.store.state_rows import state_index


def _children(row: Row) -> tuple[list, list, dict, list, list]:
    return row["criteria"], row["dependencies"], row["dependency_kinds"], row["dependency_needs"], row["start_criteria"]


class RowWriter:
    """Folds the Events a command appended onto its Task's row and saves the row, its criteria and comments in the
    caller's transaction. The row remembers the position it folded to, so a second fold skips them."""

    def write(self, db: Connection, appended: Sequence[StoredEvent], row: Row | None, seq: int) -> None:
        """Fold `appended`, a Task's new Events, onto `row` (None for its first Event) folded to `seq`, and save it. A row
        loaded with comments is passed on without them: it adds only the ones the Events list."""
        stream = appended[0].subject_id
        held: dict[str, tuple[Row | None, int]] = {} if row is None else {stream: ({**row, "comments": []}, seq)}
        children = None if row is None else deepcopy(_children(row))
        listed = fold_into(appended, held, lambda _: (None, 0), states=state_index(db, TASK_MACHINE))
        unchanged = {  # the row was read in this transaction, so its children are the stored ones
            folded["id"]
            for folded, _ in held.values()
            if children is not None and folded is not None and _children(folded) == children
        }
        from starpulse.event_log.sessions import tasks as session_tasks  # noqa: PLC0415 -- loading a native board loads no pydantic

        with state_changes.recording(db, held, appended):
            rows.save_all(db, held, replaced=listed, unchanged=unchanged)
            session_tasks.recorded(db, appended)  # a row may name the session row this makes

    @staticmethod
    def write_comments(db: Connection, appended: Sequence[StoredEvent]) -> None:
        """Add the comments `appended`, a Task's new `CommentAdded` Events, to its row's: a comment moves no lane, card
        field, criterion or dependency, so the row is neither loaded nor saved whole."""
        last = appended[-1]
        rows.add_comments(db, last.subject_id, [note(event) for event in appended], last.at, last.by, last.position)
