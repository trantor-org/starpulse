"""Lane ids for the Tasks a fold left holding a lane name and no id."""

from sqlalchemy import Connection, select, update

from starpulse.event_log.readmodel.tables import tasks
from starpulse.event_log.store.state_rows import StateIndex


def resolve_held(db: Connection, states: StateIndex) -> None:
    """Give each Task whose lane the fold could not resolve the id of the state `states` now names it.

    A Task folded while the machine lacked its lane holds the label and no id, and nothing folds it again, so its moves
    read the lane as unknown. The label columns stay the stored truth: only a row still empty is filled."""
    for label, held in (("state", "state_id"), ("previous", "previous_id")):
        column, empty = tasks.c[label], tasks.c[held].is_(None)
        for spelled in db.execute(select(column).where(empty, column.is_not(None)).distinct()).scalars():
            if found := states.resolve(None, spelled):
                db.execute(update(tasks).where(column == spelled, empty).values({held: found}))
