"""Key a link to its pull request and a task to its milestone, index the aliases, and copy each cursor into `checkpoints`.

`task_links.pull_request_id` names the `pull_requests` row a `change:github:<repo>:<n>` link's `ref` names, null for a link
naming none; `tasks.milestone_id` names a `milestones` row. `ix_tasks_aliased` finds the tasks that list an alias, which
`board_keys` did. Each settings cursor and the derived families' stamps the code still checks, and the worker state of the
pull cursors and the task actor, are copied to the checkpoint the release reads now; the rows they leave stay, for the
release before this one to read, until a later one deletes them. Nothing here drops or deletes.

Revision ID: e2b6d9a41c75
Revises: 3a7d1c5e9b28
"""

from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op
from alembic.operations import BatchOperations

revision: str = "e2b6d9a41c75"
down_revision: str | tuple[str, ...] | None = "3a7d1c5e9b28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Each settings key kept as the checkpoint of this name, its value the checkpoint's position.
_POSITIONS = {
    "skill_cost_cursor": "signal-folds:skill-cost",
    "slice_metrics_cursor": "slice-metrics",
    "signal_folds_revision": "signal-folds:revision",
}
#: Each settings key kept as the checkpoint of this name, its value the checkpoint's state.
_STATES = {
    "github_inbox_carried": "github-inbox-carried",
    "derived_stamp:snapshots": "derived-stamp:snapshots",
    "derived_stamp:refold": "derived-stamp:refold",
    "derived_stamp:lost-criteria": "derived-stamp:lost-criteria",
}
_CONFORMANCE = "conformance:checkpoint"
_PULLS_CURSOR, _PULLS_CURSOR_PREFIX = "pulls.cursor", "pulls:cursor:"
_ACTOR, _ACTOR_CHECKPOINT = "pulls.task_actor_checkpoint", "pulls:task-actor"
_ALIASED = "CREATE INDEX ix_tasks_aliased ON tasks (key, aliases) WHERE aliases != '[]'"
_LINKED = "ix_task_links_pull_request"
_PREFIX = "change:github:"
_INSERT = "INSERT OR IGNORE INTO checkpoints (name, position, state, saved_at)"


def _rebuild(table: str, change: Callable[[BatchOperations], None], *, without: tuple[str, ...] = ()) -> None:
    """Rebuild `table` around `change`, which SQLite lets only a rebuild do to a constraint; the table's indexes are made
    again after it, but those `without`."""
    kept = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :table AND sql IS NOT NULL"
            ),
            {"table": table},
        )
        .all()
    )
    for name, _ in kept:
        op.drop_index(name)
    with op.batch_alter_table(table, recreate="always") as batch:
        change(batch)
    for name, ddl in kept:
        if name not in without:
            op.execute(ddl)


def upgrade() -> None:
    _rebuild(
        "tasks",
        lambda batch: batch.create_foreign_key(
            "fk_tasks_milestone", "milestones", ["milestone_id"], ["id"], ondelete="SET NULL"
        ),
    )
    op.execute(_ALIASED)

    def add_link(batch: BatchOperations) -> None:
        batch.add_column(sa.Column("pull_request_id", sa.String(), nullable=True))
        batch.create_foreign_key(
            "fk_task_links_pull_request", "pull_requests", ["pull_request_id"], ["id"], ondelete="SET NULL"
        )

    _rebuild("task_links", add_link)
    bind = op.get_bind()
    named = [  # by the (repo, number) key, one seek each: matching the refs as text reads every row of the table
        {"link": link, "repo": repo, "number": int(number)}
        for link, ref in bind.execute(
            sa.text("SELECT id, ref FROM task_links WHERE ref LIKE :prefix"), {"prefix": _PREFIX + "%"}
        )
        for repo, _, number in [ref.removeprefix(_PREFIX).rpartition(":")]
        if number.isdecimal()
    ]
    if named:
        bind.execute(
            sa.text(
                "UPDATE task_links SET pull_request_id = (SELECT id FROM pull_requests WHERE repo = :repo AND number = :number) "
                "WHERE id = :link"
            ),
            named,
        )
    op.create_index(_LINKED, "task_links", ["pull_request_id"])

    for key, name in _POSITIONS.items():
        op.execute(
            f"{_INSERT} SELECT '{name}', CAST(value AS INTEGER), NULL, updated_at FROM settings WHERE key = '{key}'"
        )
    for key, name in _STATES.items():
        op.execute(f"{_INSERT} SELECT '{name}', 0, value, updated_at FROM settings WHERE key = '{key}'")
    op.execute(  # the position is the newest entry any stream's cursor holds
        f"{_INSERT} SELECT '{_CONFORMANCE}', "
        f"coalesce((SELECT max(CAST(value AS INTEGER)) FROM json_each(settings.value, '$.cursors')), 0), "
        f"value, updated_at FROM settings WHERE key = '{_CONFORMANCE}'"
    )
    op.execute(
        f"{_INSERT} SELECT '{_PULLS_CURSOR_PREFIX}' || cursor.key, CAST(cursor.value AS INTEGER), NULL, "
        f"worker_state.updated_at FROM worker_state, json_each(worker_state.state) AS cursor "
        f"WHERE worker_state.name = '{_PULLS_CURSOR}'"
    )
    op.execute(
        f"{_INSERT} SELECT '{_ACTOR_CHECKPOINT}', 0, state, updated_at FROM worker_state WHERE name = '{_ACTOR}'"
    )


def downgrade() -> None:
    _rebuild("task_links", lambda batch: batch.drop_column("pull_request_id"), without=(_LINKED,))
    _rebuild(
        "tasks",
        lambda batch: batch.drop_constraint("fk_tasks_milestone", type_="foreignkey"),
        without=("ix_tasks_aliased",),
    )
