"""Give a Task's row what only its stream kept, and stop the stream: nothing writes `stream_events` after this.

A task write is a compare-and-swap on `tasks.version`, so the stream's head is no longer read. The three things a reader
still took from a Task's Events move onto its row: how many times its plan was revised (`plan_revisions`), the session
each claim pinned (`pins`) and the lane request the task actor has yet to answer (`lane_request`). A milestone's write is
a compare-and-swap on `milestones.version`. Each is filled from `stream_events`, which the release before this one wrote.
The table stays, classed dead, for a later release to drop.

Revision ID: b7e1d3a95c20
Revises: b7d3e1a9c452
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7e1d3a95c20"
down_revision: str | tuple[str, ...] | None = "b7d3e1a9c452"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    ("tasks", sa.Column("plan_revisions", sa.Integer(), nullable=False, server_default="0")),
    ("tasks", sa.Column("pins", sa.JSON(), nullable=False, server_default="[]")),
    ("tasks", sa.Column("lane_request", sa.JSON(), nullable=True)),
    ("milestones", sa.Column("version", sa.Integer(), nullable=False, server_default="0")),
)
_EVENTS = (
    "SELECT subject_id, type, version, at, payload FROM stream_events "
    "WHERE +subject_kind = 'task' AND +type IN ('Claimed', 'PlanRevised', 'LaneRequested', 'LaneRequestSettled') ORDER BY id"
)


def upgrade() -> None:
    bind = op.get_bind()
    for table, column in _COLUMNS:
        if column.name not in {each["name"] for each in sa.inspect(bind).get_columns(table)}:
            op.add_column(table, column.copy())
    bind.exec_driver_sql(
        "UPDATE milestones SET version = (SELECT count(*) FROM stream_events WHERE subject_kind = 'milestone' "
        "AND subject_id = milestones.key)"
    )
    revisions: dict[str, int] = {}
    pins: dict[str, dict[str, float]] = {}
    requests: dict[str, dict] = {}
    for task, kind, version, at, payload in bind.exec_driver_sql(_EVENTS):
        body = json.loads(payload)
        if kind == "Claimed":
            pins.setdefault(task, {}).setdefault(body["assignee"], at)
        elif kind == "PlanRevised":
            revisions[task] = revisions.get(task, 0) + 1
        elif kind == "LaneRequested":
            requests[task] = {**body, "version": version, "at": at}
        elif requests.get(task, {}).get("version") == body["request"]:
            del requests[task]
    if revisions:
        bind.exec_driver_sql(
            "UPDATE tasks SET plan_revisions = ? WHERE id = ?", [(n, task) for task, n in revisions.items()]
        )
    if pins:
        bind.exec_driver_sql(
            "UPDATE tasks SET pins = ? WHERE id = ?",
            [
                (json.dumps([{"session": session, "pinned_at": at} for session, at in held.items()]), task)
                for task, held in pins.items()
            ],
        )
    if requests:
        bind.exec_driver_sql(
            "UPDATE tasks SET lane_request = ? WHERE id = ?",
            [(json.dumps(request), task) for task, request in requests.items()],
        )


def downgrade() -> None:
    for table, column in reversed(_COLUMNS):
        op.execute(
            f'ALTER TABLE "{table}" DROP COLUMN "{column.name}"'
        )  # a batch rebuild would lose the expression indexes
