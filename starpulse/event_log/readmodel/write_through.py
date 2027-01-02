"""A task command's row: written in the transaction that appends the command's Events, from the row it loaded, not a replay."""

from collections.abc import Mapping, Sequence
from copy import deepcopy

from sqlalchemy import Connection

from starpulse.contracts.values.state_values import Role
from starpulse.event_log.readmodel import card_fields, rows, state_changes
from starpulse.event_log.readmodel.fold import Row, fold_into, note
from starpulse.event_log.store import StoredEvent
from starpulse.event_log.store.board_tables import TASK_MACHINE
from starpulse.event_log.store.state_rows import state_index
from starpulse.machine_engine.model.state_roles import StateRoles


def _children(row: Row) -> tuple[list, list, dict, list, list]:
    return row["criteria"], row["dependencies"], row["dependency_kinds"], row["dependency_needs"], row["start_criteria"]


class RowWriter:
    """Folds the Events a command appended onto its Task's row and saves the row, its criteria, comments and card fields
    in the caller's transaction. The row remembers the position it folded to, so a second fold skips them."""

    def __init__(self, drawn: Mapping[str, dict] | None = None, roles: StateRoles | None = None) -> None:
        self._drawn = drawn
        self._roles = roles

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
        saved = [folded["id"] for folded, _ in held.values() if folded is not None and self.restates(row, folded)]
        card_fields.restate_phase(db, saved, self._drawn, self._roles)

    def restate(self, db: Connection, key: str) -> None:
        """Set the card fields of the Task `key` from the machine rows it holds."""
        card_fields.restate_phase(db, [key], self._drawn, self._roles)

    def restates(self, before: Row | None, after: Row) -> bool:
        """Whether a Task folded from `before` (None: new) to `after` has a phase to set or clear: it is in the working
        lane, or was."""
        working = self._roles and self._roles.meant(Role.WORKING)
        return after["state_key"] == working or (before is not None and before["state_key"] == working)

    @staticmethod
    def write_comments(db: Connection, appended: Sequence[StoredEvent]) -> None:
        """Add the comments `appended`, a Task's new `CommentAdded` Events, to its row's: a comment moves no lane, card
        field, criterion or dependency, so the row is neither loaded nor saved whole."""
        last = appended[-1]
        rows.add_comments(db, last.subject_id, [note(event) for event in appended], last.at, last.by, last.position)
