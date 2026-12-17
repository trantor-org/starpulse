"""A task command's row: written in the transaction that appends the command's Events, from the row it loaded, not a replay."""

from collections.abc import Mapping, Sequence
from copy import deepcopy

from sqlalchemy import Connection

from starpulse.event_log.readmodel import card_fields, rows
from starpulse.event_log.readmodel.fold import Row, fold_into, note
from starpulse.event_log.store import StoredEvent
from starpulse.event_log.store.board_tables import TASK_MACHINE
from starpulse.event_log.store.state_rows import state_index
from starpulse.machine_engine.model.state_roles import StateRoles


class RowWriter:
    """Folds the Events a command appended onto its Task's row and saves the row, its criteria, comments and card fields
    in the caller's transaction. The row remembers the position it folded to, so a second fold skips them."""

    def __init__(self, drawn: Mapping[str, dict] | None = None) -> None:
        self._drawn = drawn
        self._roles = StateRoles.of_drawn(drawn["board"]) if drawn and "board" in drawn else None

    def write(self, db: Connection, appended: Sequence[StoredEvent], row: Row | None, seq: int) -> None:
        """Fold `appended`, a Task's new Events, onto `row` (None for its first Event) folded to `seq`, and save it. A row
        loaded with comments is passed on without them: it adds only the ones the Events list."""
        stream = appended[0].subject_id
        held: dict[str, tuple[Row | None, int]] = {} if row is None else {stream: ({**row, "comments": []}, seq)}
        children = None if row is None else (deepcopy(row["criteria"]), list(row["dependencies"]))
        listed = fold_into(appended, held, lambda _: (None, 0), states=state_index(db, TASK_MACHINE))
        unchanged = {  # the row was read in this transaction, so its children are the stored ones
            folded["id"]
            for folded, _ in held.values()
            if children is not None and folded is not None and (folded["criteria"], folded["dependencies"]) == children
        }
        rows.save_all(db, held, replaced=listed, unchanged=unchanged)
        working = self._roles and self._roles.working
        # a Task neither in the working lane nor leaving it has no phase to set or clear
        saved = [
            folded["id"]
            for folded, _ in held.values()
            if folded is not None
            and (folded["state_key"] == working or (row is not None and row["state_key"] == working))
        ]
        card_fields.restate_phase(db, saved, self._drawn, self._roles)

    @staticmethod
    def write_comments(db: Connection, appended: Sequence[StoredEvent]) -> None:
        """Add the comments `appended`, a Task's new `CommentAdded` Events, to its row's: a comment moves no lane, card
        field, criterion or dependency, so the row is neither loaded nor saved whole."""
        last = appended[-1]
        rows.add_comments(db, last.subject_id, [note(event) for event in appended], last.at, last.position)

    @staticmethod
    def write_memories(db: Connection, appended: Sequence[StoredEvent], held: dict[str, tuple[Row, int]]) -> None:
        """Fold `appended`, the `actor_memory` edits of many Tasks, onto their rows in `held` (each folded to its `seq`) and save them
        all at once: such an edit moves no card field, so none is restated."""
        states = state_index(db, TASK_MACHINE)
        rows.save_all(db, held, replaced=fold_into(appended, held, lambda _: (None, 0), states=states))
