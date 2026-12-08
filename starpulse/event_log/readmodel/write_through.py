"""A task command's row: written in the transaction that appends the command's Events, from the row it loaded, not a replay."""

from collections.abc import Mapping, Sequence

from sqlalchemy import Connection

from starpulse.event_log.readmodel import card_fields, rows
from starpulse.event_log.readmodel.fold import Row, fold_into
from starpulse.event_log.readmodel.search_row import SearchIndex, index_row
from starpulse.event_log.store import StoredEvent
from starpulse.event_log.store.machine_registry import TASK_MACHINE
from starpulse.event_log.store.state_rows import state_index
from starpulse.machine_engine.model.state_roles import StateRoles


class RowWriter:
    """Folds the Events a command appended onto its Task's row and saves the row, its criteria, comments, card fields and
    search entry in the caller's transaction. The row remembers the position it folded to, so the projector skips them."""

    def __init__(self, drawn: Mapping[str, dict] | None = None, search: SearchIndex | None = None) -> None:
        self._drawn = drawn
        self._search = search
        self._roles = StateRoles.of_drawn(drawn["board"]) if drawn and "board" in drawn else None

    def write(self, db: Connection, appended: Sequence[StoredEvent], row: Row | None, seq: int) -> None:
        """Fold `appended`, a Task's new Events, onto `row` (None for its first Event) folded to `seq`, and save it. A row
        loaded with comments is passed on without them: it adds only the ones the Events list."""
        stream = appended[0].subject_id
        held: dict[str, tuple[Row | None, int]] = {} if row is None else {stream: ({**row, "comments": []}, seq)}
        listed = fold_into(appended, held, lambda _: (None, 0), states=state_index(db, TASK_MACHINE))
        rows.save_all(db, held, replaced=listed)
        saved = [folded["id"] for folded, _ in held.values()]
        card_fields.restate_phase(db, saved, self._drawn, self._roles)
        if self._search is not None and (full := rows.load(db, saved[0])) is not None:
            index_row(self._search, db, full)

    @staticmethod
    def write_memories(db: Connection, appended: Sequence[StoredEvent], held: dict[str, tuple[Row, int]]) -> None:
        """Fold `appended`, the `actor_memory` edits of many Tasks, onto their rows in `held` (each folded to its `seq`) and save them
        all at once: such an edit moves no card field and changes no search entry, so neither is restated."""
        states = state_index(db, TASK_MACHINE)
        rows.save_all(db, held, replaced=fold_into(appended, held, lambda _: (None, 0), states=states))
