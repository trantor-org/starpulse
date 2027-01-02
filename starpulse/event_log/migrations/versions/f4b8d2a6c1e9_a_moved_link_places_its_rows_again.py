"""A new version that opens a linked machine in another state places that machine's rows again.

Revision e6c2a9f4b1d7's trigger on an active version's change placed only the rows of a newly linked machine, so a row
stayed current under a parent state the version no longer opened it in. A row whose `parent_state_id` no longer opens
its machine now takes the state that does: the one a current row of its task stands in, else the first a machine linking
it declares, its own parent's before another's, so a later move there finds it, else none, which leaves it. A row left
with none is placed the same way once a version links its machine again, by either trigger on an active version. The
upgrade corrects the rows already stored. It writes only `parent_state_id` and `left_on`, and deletes no row.

Revision ID: f4b8d2a6c1e9
Revises: a7d3c9e1f5b2
"""

import json
from collections.abc import Sequence
from pathlib import Path

from alembic import op
from alembic.script import ScriptDirectory

revision: str = "f4b8d2a6c1e9"
down_revision: str | tuple[str, ...] | None = "a7d3c9e1f5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PLACED_BY = "e6c2a9f4b1d7"
_ON_INSERT, _ON_UPDATE = "tg_machine_active_insert_places", "tg_machine_active_update_places"
#: The machine of the parent state a row names.
_PARENT = "(SELECT machine_id FROM machine_states WHERE id = machine_tasks.parent_state_id)"


def _earlier():
    return ScriptDirectory(str(Path(__file__).parents[1])).get_revision(_PLACED_BY).module


def _stale(among: str) -> str:
    return (
        "task_id IS NOT NULL AND parent_state_id IS NOT NULL"
        f" AND (machine_id, parent_state_id) NOT IN ({_earlier()._OPENS}) AND {among}"
    )


def _placed_under(rows: str, preferred: str) -> str:
    """Put each of `rows` under the parent state that now opens it, taking a declared one of machine `preferred` first."""
    placed = _earlier()
    current = placed._opener("p.entered_on DESC", " AND p.left_on IS NULL")
    declared = (
        f"(SELECT s.id FROM {placed._LINKS} CROSS JOIN machine_states s ON s.machine_id = a.machine_id"
        " AND s.key = json_extract(l.value, '$.state') WHERE c.id = machine_tasks.machine_id"
        f" ORDER BY a.machine_id IS NOT {preferred}, l.key LIMIT 1)"
    )
    opener = f"coalesce({current}, {declared})"
    return (
        f"UPDATE machine_tasks SET parent_state_id = {opener}, left_on = CASE WHEN {opener} IS NULL"
        f" THEN coalesce(left_on, active_on) ELSE left_on END WHERE {rows};"
    )


def _unplaced(linked: str) -> str:
    """Place the rows of the machines `linked` picks that were left with no opener, as a dropped link leaves them:
    e6c2a9f4b1d7's `_activated` places only current ones."""
    rows = f"task_id IS NOT NULL AND parent_state_id IS NULL AND left_on IS NOT NULL AND {linked}"
    return _placed_under(rows, "new.machine_id")


def _triggers() -> dict[str, str]:
    placed = _earlier()
    # every task holding a row of a machine either version links, as a row left with no opener leaves those under it
    linked = f"{placed._children('old.machine_version_id')} UNION {placed._children('new.machine_version_id')}"
    stale = _stale("parent_state_id IN (SELECT id FROM machine_states WHERE machine_id = new.machine_id)")
    return {
        _ON_INSERT: (
            f"AFTER INSERT ON machine_active BEGIN {_unplaced(placed._FIRST)} "
            f"{placed._activated(placed._FIRST, f'machine_id = new.machine_id OR {placed._FIRST}')} END"
        ),
        _ON_UPDATE: (
            "AFTER UPDATE OF machine_version_id ON machine_active"
            " WHEN new.machine_version_id IS NOT old.machine_version_id"
            f" BEGIN {_placed_under(stale, 'new.machine_id')} {_unplaced(placed._ADDED)} "
            + placed._settle(
                f"task_id IN (SELECT task_id FROM machine_tasks WHERE machine_id IN ({linked}))", "active_on"
            )
            + f" {placed._activated(placed._ADDED, placed._ADDED)} END"
        ),
    }


def upgrade() -> None:
    """Replace the triggers, then place again the rows left current under a state no longer opening them. A row under a
    removed machine keeps its parent state, by which that machine's return takes it back."""
    db = op.get_bind()
    for name, body in _triggers().items():
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
        db.exec_driver_sql(f"CREATE TRIGGER {name} {body}")
    among = f"{_PARENT} IN (SELECT machine_id FROM machine_active)"
    tasks = db.exec_driver_sql(f"SELECT DISTINCT task_id FROM machine_tasks WHERE {_stale(among)}").scalars().all()
    if tasks:
        db.exec_driver_sql(_placed_under(_stale(among), _PARENT))
        named = json.dumps(tasks)
        db.exec_driver_sql(
            _earlier()._settle("task_id IN (SELECT value FROM json_each(?))", "active_on"), (named, named)
        )


def downgrade() -> None:
    """Restore the triggers the release before runs; the corrected rows stand, as it reads them the same."""
    db = op.get_bind()
    for name in (_ON_INSERT, _ON_UPDATE):
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
        db.exec_driver_sql(f"CREATE TRIGGER {name} {_earlier()._TRIGGERS[name]}")
