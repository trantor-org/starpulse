"""Task lanes a retired state row holds that a version has since declared."""

from sqlalchemy import Connection, select, update

from starpulse.event_log.readmodel.tables import tasks
from starpulse.event_log.store.state_rows import StateIndex
from starpulse.event_log.tables import machine_states


def resolve_held(db: Connection, states: StateIndex) -> None:
    """Point each Task whose lane is a state row no version declared at the state `states` now names by that row's label.

    A Task folded while the machine lacked its lane holds the retired row made for it, and nothing folds it again, so its
    moves read the lane as unknown. Only a row with no role is moved: a state a version declares keeps its Tasks."""
    for column in (tasks.c.state_id, tasks.c.previous_id):
        held = select(column).where(column.is_not(None)).distinct()
        retired = select(machine_states.c.id, machine_states.c.label).where(
            machine_states.c.id.in_(held), machine_states.c.role.is_(None)
        )
        for old, label in db.execute(retired).all():
            if (found := states.find(label)) and found != old:
                db.execute(update(tasks).where(column == old).values({column.key: found}))
