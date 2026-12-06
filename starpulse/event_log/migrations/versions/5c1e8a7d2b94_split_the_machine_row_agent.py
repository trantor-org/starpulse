"""A machine row holds its step count, the trail a list sends and the data each step carried, instead of the drawn agent
as one JSON text that repeated the row's columns and its task's key and title."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5c1e8a7d2b94"
down_revision: str | tuple[str, ...] | None = "4aec4004eced"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_TABLE = "machine_tasks"
#: A session id, which never names a row.
_SESSION = "'" + "-".join("[0-9a-f]" * length for length in (8, 4, 4, 4, 12)) + "'"
#: The trail a list sends: each step's fields, `id` null for one with none, in the stored order.
_TRAIL = """(SELECT json_group_array(json_object('state', step.value -> 'state', 'event', step.value -> 'event',
    'at', step.value -> 'at', 'id', step.value -> 'id') ORDER BY step.key) FROM json_each(agent, '$.trail') AS step)"""
#: What each step carried, in the trail's order; null for a row whose steps carried nothing.
_STEP_DATA = """CASE WHEN EXISTS (SELECT 1 FROM json_each(agent, '$.trail') AS step WHERE step.value -> 'data' IS NOT NULL)
    THEN (SELECT json_group_array(step.value -> 'data' ORDER BY step.key) FROM json_each(agent, '$.trail') AS step) END"""
#: The key a row's task answers to.
_KEY = f"""coalesce(
    (SELECT "key" FROM tasks WHERE tasks.id = {_TABLE}.task_id),
    (SELECT task."key" FROM board_keys AS stamp JOIN tasks AS task ON task.id = stamp.task_id
        WHERE stamp.token = {_TABLE}.task_id AND stamp.kind = 'uuid'),
    task_id)"""
#: A stored step as the agent drew it: no null `id`, and its data when it carried any.
_STEP = f"""(SELECT CASE WHEN data IS NULL OR data = 'null' THEN drawn ELSE json_set(drawn, '$.data', json(data)) END
    FROM (SELECT json_patch('{{}}', step.value) AS drawn, {_TABLE}.step_data -> ('$[' || step.key || ']') AS data))"""
_AGENT = f"""(SELECT json_object('id', task, 'title', CASE WHEN task GLOB {_SESSION} THEN {_TABLE}.machine ELSE task END,
    'model', '', 'task', task, 'state', {_TABLE}.state, 'steps', {_TABLE}.steps,
    'trail', json((SELECT json_group_array(json({_STEP}) ORDER BY step.key) FROM json_each({_TABLE}.trail) AS step)),
    'active', json(printf('%!.17g', {_TABLE}.active_at))) FROM (SELECT {_KEY} AS task))"""
#: A rollback loses nothing, so a value neither shape describes is carried whole: an `agent` with no trail list sits in
#: `trail` under `steps` -1, and columns whose `trail` is no list sit in `agent` under `kept`.
_DRAWN = "json_type(agent, '$.trail') IS 'array'"
_KEPT = "json_type(agent, '$.kept') IS 'array'"
_SPLIT = f"""UPDATE {_TABLE} SET
    steps = CASE WHEN {_DRAWN} THEN agent ->> 'steps' WHEN {_KEPT} THEN agent ->> '$.kept[0]' ELSE -1 END,
    trail = CASE WHEN {_DRAWN} THEN {_TRAIL} WHEN {_KEPT} THEN agent ->> '$.kept[1]' ELSE agent END,
    step_data = CASE WHEN {_DRAWN} THEN {_STEP_DATA} WHEN {_KEPT} THEN agent ->> '$.kept[2]' END"""
_JOIN = f"""UPDATE {_TABLE} SET agent = CASE WHEN steps = -1 THEN trail WHEN json_type(trail) IS 'array' THEN {_AGENT}
    ELSE json_object('kept', json_array(steps, trail, step_data)) END"""


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    # A store stamped back to an earlier revision runs this again on a table it already split.
    if "agent" not in _columns():
        return
    op.add_column(_TABLE, sa.Column("steps", sa.Integer(), nullable=True))
    op.add_column(_TABLE, sa.Column("trail", sa.Text(), nullable=True))
    op.add_column(_TABLE, sa.Column("step_data", sa.JSON(), nullable=True))
    op.execute(_SPLIT)
    with op.batch_alter_table(_TABLE) as table:
        table.alter_column("steps", existing_type=sa.Integer(), nullable=False)
        table.alter_column("trail", existing_type=sa.Text(), nullable=False)
        table.drop_column("agent")


def downgrade() -> None:
    op.add_column(_TABLE, sa.Column("agent", sa.JSON(), nullable=True))
    op.execute(_JOIN)
    with op.batch_alter_table(_TABLE) as table:
        table.alter_column("agent", existing_type=sa.JSON(), nullable=False)
        for name in ("steps", "trail", "step_data"):
            table.drop_column(name)
