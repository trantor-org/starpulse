"""Set the state of each thing's latest `machine_events` entry, by time, to the state of its `machine_tasks` row.

A `qa` round stored a step behind also gets its earlier states right, from the row's trail, which holds only the newest
steps, in the order they arrived: an entry older than those keeps its state, as do a round's earlier entries when that
is not the order recorded. Each entry changed keeps its old state in
`machine_event_old_states`, from which the downgrade puts it back.

Revision ID: d6f1b9c3a7e2
Revises: c8d3a6f1b9e5
"""

import json
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from uuid import uuid7

import sqlalchemy as sa
from alembic import op

revision: str = "d6f1b9c3a7e2"
down_revision: str | tuple[str, ...] | None = "c8d3a6f1b9e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Each latest entry whose state is not its row's: its id, its state and the row's. A row names a task or a run.
_LATEST = """
SELECT e.id, e.state_id, t.state_id FROM machine_tasks t JOIN machine_events e ON e.id = CASE WHEN t.task_id IS NULL
  THEN (SELECT id FROM machine_events WHERE run = t.run AND machine_id = t.machine_id
        ORDER BY occurred_on DESC, seq DESC LIMIT 1)
  ELSE (SELECT id FROM machine_events WHERE task_id = t.task_id AND machine_id = t.machine_id
        ORDER BY occurred_on DESC, seq DESC LIMIT 1) END
WHERE e.state_id IS NOT t.state_id
"""
_ROUNDS = """
SELECT t.machine_id, t.task_id, t.run, t.state_id, t.trail FROM machine_tasks t JOIN machines m ON m.id = t.machine_id
WHERE m.name = 'qa'
"""
_ENTRIES = """
SELECT id, event, occurred_on, state_id FROM machine_events
WHERE machine_id = :machine AND {key} = :thing ORDER BY seq
"""


def _rounds_behind(db: sa.Connection) -> Iterator[tuple[str, str, str]]:
    """Each `qa` entry whose state is not its trail step's, as `_LATEST` gives one, where the trail ends in the row's.

    An entry that holds no state is left out: only the latest one is given a state.
    """
    states = {
        (machine, key): state
        for machine, key, state in db.execute(sa.text('SELECT machine_id, "key", id FROM machine_states'))
    }
    for machine, task, run, state, trail in db.execute(sa.text(_ROUNDS)).all():
        steps = json.loads(trail)
        if not steps or states.get((machine, steps[-1]["state"])) != state:
            continue
        place_and_state = {
            (step["event"], datetime.fromtimestamp(step["at"], UTC).replace(tzinfo=None)): (
                place,
                states.get((machine, step["state"])),
            )
            for place, step in enumerate(steps)
        }
        entries = sa.text(_ENTRIES.format(key="run" if task is None else "task_id"))
        named = [
            (*place_and_state[key], entry, old)
            for entry, event, at, old in db.execute(entries, {"machine": machine, "thing": task or run})
            if (key := (event, datetime.fromisoformat(at))) in place_and_state
        ]
        places = [place for place, *_ in named]
        if places != sorted(places):
            continue  # the trail's states may be ones the round never had
        for _, new, entry, old in named:
            if old is not None and new is not None and new != old:
                yield entry, old, new


def upgrade() -> None:
    old_states = op.create_table(
        "machine_event_old_states",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("machine_event_id", sa.String(), nullable=False),
        sa.Column("state_id", sa.String(length=36), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("machine_event_id"),
        sa.ForeignKeyConstraint(["state_id"], ["machine_states.id"], initially="DEFERRED", deferrable=True),
        if_not_exists=True,  # a downgrade leaves the table
    )
    db = op.get_bind()
    # `_LATEST` comes last, as the latest entry takes the row's state whatever its own step left.
    changed = {entry: (old, new) for entry, old, new in [*_rounds_behind(db), *db.execute(sa.text(_LATEST))]}
    if not changed:
        return
    db.execute(
        sa.insert(old_states),
        [{"id": str(uuid7()), "machine_event_id": entry, "state_id": old} for entry, (old, _) in changed.items()],
    )
    db.execute(
        sa.text("UPDATE machine_events SET state_id = :new WHERE id = :entry"),
        [{"entry": entry, "new": new} for entry, (_, new) in changed.items()],
    )


def downgrade() -> None:
    """Put the old states back and leave the table, emptied: the release before ignores it."""
    op.execute(
        "UPDATE machine_events SET state_id = o.state_id FROM machine_event_old_states o"
        " WHERE o.machine_event_id = machine_events.id"
    )
    op.execute("DELETE FROM machine_event_old_states")
