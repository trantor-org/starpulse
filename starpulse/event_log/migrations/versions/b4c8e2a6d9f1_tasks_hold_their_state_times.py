"""Store each task's closed time per state and completion time, and on each dependency whether it is done.

`state_times` holds `{seconds, stays}` per Board state, filled from `machine_events` as `history.worked` totals them: a row
repeating the state the task holds opens no stay, and the open stay is not counted. `completed_at` is when a task in a done
state, or archived from one, reached it. `task_dependencies.done` is whether the task waited on is archived or done. A
rollback leaves the columns, which the release before ignores.

Revision ID: b4c8e2a6d9f1
Revises: e7b3d9a5c1f8
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b4c8e2a6d9f1"
down_revision: str | tuple[str, ...] | None = "e7b3d9a5c1f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BOARD = "(SELECT id FROM machines WHERE name = 'board')"
_STATES = f"(SELECT id FROM machine_states WHERE role = '{{}}' AND machine_id = {_BOARD})"
_DONE = _STATES.format("done")
#: Whole microseconds since the epoch of a stored time, so stays add exactly.
_MICROS = "(unixepoch({0}) * 1000000 + CAST(substr({0}, 21) AS INTEGER))"
_STATE_TIMES = f"""
WITH seen AS (
    SELECT task_id, state_id, occurred_at AS at, seq,
        lag(state_id) OVER (PARTITION BY task_id ORDER BY occurred_at, seq) AS held
    FROM machine_events WHERE task_id IS NOT NULL AND state_id IS NOT NULL AND machine_id = {_BOARD}
), moved AS (
    SELECT task_id, state_id, at, lead(at) OVER (PARTITION BY task_id ORDER BY at, seq) AS left_at
    FROM seen WHERE state_id IS NOT held
), totals AS (
    SELECT task_id, s.key AS state, count(*) AS stays,
        total({_MICROS.format("left_at")} - {_MICROS.format("at")}) / 1000000.0 AS seconds
    FROM moved JOIN machine_states AS s ON s.id = moved.state_id WHERE left_at IS NOT NULL GROUP BY task_id, s.key
)
UPDATE tasks SET state_times = found.times FROM (
    SELECT task_id, json_group_object(state, json_object('seconds', seconds, 'stays', stays)) AS times
    FROM totals GROUP BY task_id
) AS found WHERE tasks.id = found.task_id
"""
#: A task in a done state entered it at `entered_at`; one archived out of it, at its last move into that state.
_COMPLETED = f"""
UPDATE tasks SET completed_at = CASE WHEN state_id IN {_DONE} THEN entered_at ELSE
    (SELECT max(occurred_at) FROM machine_events AS e WHERE e.task_id = tasks.id AND e.state_id = tasks.previous_id)
END
WHERE state_id IN {_DONE} OR (state_id IN {_STATES.format("final")} AND previous_id IN {_DONE})
"""
_DEPENDENCIES_DONE = f"""
UPDATE task_dependencies SET done = 1 WHERE depends_on_task_id IN
    (SELECT id FROM tasks WHERE archived_at IS NOT NULL OR state_id IN {_DONE})
"""


def upgrade() -> None:
    op.add_column("tasks", sa.Column("state_times", sa.JSON(), nullable=False, server_default="{}"))
    op.add_column("tasks", sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("task_dependencies", sa.Column("done", sa.Boolean(), nullable=False, server_default=sa.false()))
    for backfill in (_STATE_TIMES, _COMPLETED, _DEPENDENCIES_DONE):
        op.execute(backfill)


def downgrade() -> None:
    """Leave the columns: the release before ignores them, and dropping one needs the release that stopped using it."""
