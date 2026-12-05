"""Rename every table off the `starpulse_` prefix: the store is a file only StarPulse writes, so no name can collide.

The indexes named after those tables are made again under the new names; the store's `PRAGMA optimize` on the next
connection rebuilds their planner statistics. `starpulse.event_log.migrate` renames the chain's own version table, which
Alembic writes after this revision returns.

Revision ID: 4aec4004eced
Revises: cab2726986d2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4aec4004eced"
down_revision: str | tuple[str, ...] | None = "cab2726986d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_PREFIX = "starpulse_"
#: Named one by one, so the downgrade prefixes these and no table another owner added. The search tables and the policy
#: version table are made outside the chain, so a store may lack them.
_TABLES = [
    "board_keys",
    "checkpoints",
    "daily_report",
    "doc_index",
    "events",
    "lane_changes",
    "latest_events",
    "learned_steps",
    "leases",
    "machine_active",
    "machine_events",
    "machine_tasks",
    "machine_versions",
    "milestones",
    "operator_policy_version",
    "point_spend",
    "policy_active",
    "policy_versions",
    "pull_requests",
    "retired_tasks",
    "scheduler_runs",
    "session_tasks",
    "settings",
    "signal_fold_parts",
    "signal_folds",
    "snapshot_deltas",
    "stays",
    "stream_events",
    "task_comments",
    "task_criteria",
    "task_facets",
    "task_links",
    "task_pending",
    "task_phase_spend",
    "task_search",
    "task_sessions",
    "task_vector_values",
    "task_vectors",
    "tasks",
    "traces",
    "worker_state",
]


def upgrade() -> None:
    _rename({f"{_PREFIX}{name}": name for name in _TABLES})


def downgrade() -> None:
    _rename({name: f"{_PREFIX}{name}" for name in _TABLES})


def _rename(names: dict[str, str]) -> None:
    bind = op.get_bind()
    present = set(sa.inspect(bind).get_table_names())
    names = {old: new for old, new in names.items() if old in present}
    for old, new in names.items():
        # The policy chain may run before a new store's first migration, and makes its tables under their new names; a
        # refused run leaves its version table there empty.
        if new in present:
            if not bind.exec_driver_sql(f"SELECT 1 FROM {old} LIMIT 1").first():
                op.drop_table(old)
                continue
            if not bind.exec_driver_sql(f"SELECT 1 FROM {new} LIMIT 1").first():
                op.drop_table(new)
        op.rename_table(old, new)
    _rename_indexes(bind, set(names.values()))


def _rename_indexes(bind: sa.Connection, tables: set[str]) -> None:
    """Make each index of the renamed tables again under its table's new naming; SQLite renames none."""
    made = bind.exec_driver_sql(
        "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
    ).all()
    for index, table, sql in made:
        if table not in tables:
            continue
        # An index is `ix_` or `ux_` and a name, or its table's name and a suffix, as the search index's are.
        kind = index[:3] if index.startswith(("ix_", "ux_")) else ""
        prefix = _PREFIX if table.startswith(_PREFIX) else ""
        renamed = kind + prefix + index.removeprefix(kind).removeprefix(_PREFIX)
        op.execute(f"DROP INDEX {index}")
        op.execute(sql.replace(index, renamed, 1))
