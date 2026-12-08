"""A Task row as the search index holds it."""

from collections.abc import Sequence
from typing import Protocol

from sqlalchemy import Connection

from starpulse.event_log.readmodel.fold import Row
from starpulse.event_log.store.board_tables import TASK_MACHINE
from starpulse.event_log.store.state_rows import StateIndex, state_index

#: The roles of the states in which a task has finished, as the search index dates it.
_FINISHED = frozenset({"done", "final"})


class SearchIndex(Protocol):
    """What the projector needs of a search index: a context's index implements it, so the kernel imports no context."""

    def index_fields(
        self,
        task_id: str,
        *,
        key: str,
        title: str,
        description: str,
        criteria: Sequence[str],
        notes: str,
        lane: str,
        labels: Sequence[str],
        finished_at: float | None = None,
        connection: Connection | None = None,
        comments: str = "",
    ) -> None: ...


def index_row(search: SearchIndex, db: Connection, row: Row, states: StateIndex | None = None) -> None:
    """Make the search index hold the Task's row: an archived Task is found in the archived lane, unless it is Done."""
    role = (states or state_index(db, TASK_MACHINE)).role_of(row["state_id"])
    done = role == "done"
    finished = row["archived"] or role in _FINISHED
    search.index_fields(
        row["uuid"] or row["id"],  # a stream whose id is no UUID is the task's own key
        key=row["id"],
        title=row["title"],
        description=row["description"],
        criteria=[item["text"] for item in row["criteria"] if item["kind"] == "ac"],
        notes=row["notes"],
        comments="\n".join(comment["text"] for comment in row["comments"]),
        lane="archived" if row["archived"] and not done else row["state"],
        labels=row["labels"],
        finished_at=row["updated_at"] if finished else None,
        connection=db,
    )
