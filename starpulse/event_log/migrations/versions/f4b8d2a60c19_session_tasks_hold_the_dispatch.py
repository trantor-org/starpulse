"""A session's newest dispatch stands on its `session_tasks` row, where the idle hook reads it, in place of `latest_events`.

The row gains the session name the dispatch carried, the holder it replaced, whether it resumed a parked session and
when, and takes the newest `SESSION_DISPATCHED` of each task from `latest_events` onto the task's newest session row,
which nothing reads or writes after this revision. A pull request's failing rollup gains the check and time that failed it,
which the rollup consumer compares to tell a repeated failure, from the newest `ROLLUP_FAILING` of `latest_events`.

Revision ID: f4b8d2a60c19
Revises: b6d2f8a4c0e1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f4b8d2a60c19"
down_revision: str | tuple[str, ...] | None = "b6d2f8a4c0e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW = (
    sa.Column("dispatch_name", sa.String()),
    sa.Column("replaces", sa.String()),
    sa.Column("rebind", sa.Boolean()),
    sa.Column("dispatched_at", sa.Float()),
)
_DATA = "json_extract(l.fields, '$.data.{}')"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    held = {column["name"] for column in inspector.get_columns("session_tasks")}
    for column in _NEW:
        if column.name not in held:
            op.add_column("session_tasks", column.copy())
    op.create_index("ix_session_tasks_task", "session_tasks", ["task", "dispatched_at"], if_not_exists=True)
    if "latest_events" in inspector.get_table_names():
        session, replaces, rebind = (_DATA.format(name) for name in ("session", "replaces", "rebind"))
        op.execute(
            sa.text(
                "UPDATE session_tasks SET "
                "dispatch_name = d.name, replaces = d.replaces, rebind = d.rebind, dispatched_at = d.at "
                f"FROM (SELECT l.task_uuid AS task, l.occurred_at AS at, {session} AS name, {replaces} AS replaces, "
                f"COALESCE({rebind}, 0) AS rebind FROM latest_events AS l "
                "WHERE l.machine = 'harness' AND l.event = 'SESSION_DISPATCHED' AND l.task_uuid IS NOT NULL) AS d "
                "WHERE session_tasks.task IN (d.task, (SELECT t.key FROM tasks AS t WHERE t.id = d.task)) "
                "AND session_tasks.at = (SELECT max(m.at) FROM session_tasks AS m WHERE m.task = session_tasks.task)"
            )
        )
        op.execute(
            sa.text(
                "UPDATE pull_requests SET rollup = json_set(pull_requests.rollup, '$.check', d.chk, '$.failed_at', d.at) "
                "FROM (SELECT json_extract(l.fields, '$.data.repository') AS repo, json_extract(l.fields, '$.data.pr') AS pr, "
                "json_extract(l.fields, '$.data.sha') AS sha, json_extract(l.fields, '$.data.check') AS chk, "
                "json_extract(l.fields, '$.data.at') AS at FROM latest_events AS l "
                "WHERE l.machine = 'pr-checks' AND l.event = 'ROLLUP_FAILING') AS d "
                "WHERE d.chk IS NOT NULL AND pull_requests.repo = d.repo AND pull_requests.number = d.pr "
                "AND json_extract(pull_requests.rollup, '$.sha') = d.sha "
                "AND json_extract(pull_requests.rollup, '$.state') = 'failing' "
                "AND json_extract(pull_requests.rollup, '$.check') IS NULL"
            )
        )


def downgrade() -> None:
    op.drop_index("ix_session_tasks_task", "session_tasks")
    with op.batch_alter_table("session_tasks") as batch:
        for column in _NEW:
            batch.drop_column(column.name)
