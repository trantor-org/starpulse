"""A task's Stays are computed from its machine events, and its spend is kept per event in `task_spend`.

`stays` and `point_spend` are dropped. Each Stay's spend column and each point of `point_spend` is written as
`task_spend` rows on the `machine_events` row that opened it: a Stay's by its task, machine and entry time, a point's by
its task and time. A row with no such event cannot be placed and is logged with its count, not carried. A downgrade
writes `stays` and `point_spend` again from the events and `task_spend` rows, with no spend on a Stay (a point holds it
all now) and a point for each event its spend names.

Revision ID: d4a9c2e7b153
Revises: a3f9c2d71b58
"""

import json
import logging
import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "d4a9c2e7b153"
down_revision: str | tuple[str, ...] | None = "a3f9c2d71b58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

renames_or_drops = True

log = logging.getLogger(__name__)

_EVENT = (
    "(SELECT e.id FROM machine_events AS e WHERE e.task_id = {task} AND e.state IS NOT NULL AND {where} "
    "ORDER BY e.seq {order} LIMIT 1)"
)
#: A stay's legacy spend, with the event that opened it: the first row of its task, machine and time.
_STAYS = (
    "SELECT s.spend, "
    + _EVENT.format(order="ASC", task="s.task_id", where="e.machine = s.machine AND e.occurred_at = s.entered_at")
    + " FROM stays AS s WHERE s.spend IS NOT NULL AND s.spend NOT IN ('[]', 'null')"
)
#: A point, with an event of its task at its time.
_POINTS = (
    "SELECT p.id, p.model, p.effort, p.steps, p.input, p.output, p.cache_read, p.cache_write, p.wte, p.compactions, "
    + _EVENT.format(order="DESC", task="p.task_id", where="e.occurred_at = p.at")
    + " FROM point_spend AS p"
)
_COLUMNS = ("steps", "input", "output", "cache_read", "cache_write", "wte", "compactions")
_INSERT = (
    "INSERT INTO task_spend (id, machine_event_id, model, effort, steps, input, output, cache_read, cache_write, wte, "
    "compactions) VALUES (:id, :event, :model, :effort, :steps, :input, :output, :cache_read, :cache_write, :wte, "
    ":compactions)"
)


def upgrade() -> None:
    db = op.get_bind()
    op.create_table(
        "task_spend",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("machine_event_id", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("effort", sa.String(), nullable=False),
        sa.Column("steps", sa.Integer(), nullable=False),
        sa.Column("input", sa.Integer(), nullable=False),
        sa.Column("output", sa.Integer(), nullable=False),
        sa.Column("cache_read", sa.Integer(), nullable=False),
        sa.Column("cache_write", sa.Integer(), nullable=False),
        sa.Column("wte", sa.Float(), nullable=False),
        sa.Column("compactions", sa.Integer(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(["machine_event_id"], ["machine_events.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("machine_event_id", "model", "effort"),
    )
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    unplaced = 0

    def add(event: str | None, ident: str | None, model: str, effort: str | None, spent: dict[str, Any]) -> None:
        nonlocal unplaced
        if event is None:
            unplaced += 1
            return
        row = rows.setdefault(
            (event, model, effort or ""),
            {"id": ident or str(uuid.uuid7()), "event": event, "model": model, "effort": effort or ""}
            | dict.fromkeys(_COLUMNS, 0),
        )
        for name in _COLUMNS:
            row[name] += spent.get(name) or 0

    for text, event in db.execute(sa.text(_STAYS)):
        pairs = json.loads(text)
        for pair in pairs if isinstance(pairs, list) else ():
            add(event, None, pair["model"], pair.get("effort"), pair)
    for ident, model, effort, *spent, event in db.execute(sa.text(_POINTS)):
        add(event, ident, model, effort, dict(zip(_COLUMNS, spent, strict=True)))
    if unplaced:
        log.warning("%s spend rows have no machine event at their time and are not carried", unplaced)
    if rows:
        db.execute(sa.text(_INSERT), list(rows.values()))
    op.drop_table("stays")
    op.drop_table("point_spend")


#: A Stay only of a task the release before keys it to, as its foreign key demands; a point of any, so no spend is lost.
_STAYS_BACK = """
SELECT task_id, machine, state, occurred_at, nxt - occurred_at FROM (
    SELECT task_id, machine, state, occurred_at,
        lead(occurred_at) OVER (PARTITION BY task_id, machine ORDER BY occurred_at, seq) AS nxt
    FROM machine_events WHERE task_id IN (SELECT id FROM tasks) AND state IS NOT NULL
) GROUP BY task_id, machine, occurred_at
"""
_STAYS_WRITE = (
    "INSERT INTO stays (id, task_id, machine, state, entered_at, seconds, reconstructed, spend) "
    "VALUES (:id, :task, :machine, :state, :at, :seconds, 0, '[]')"
)
_POINTS_BACK = """
INSERT INTO point_spend (id, task_id, at, model, effort, steps, input, output, cache_read, cache_write, wte, compactions)
SELECT min(s.id), e.task_id, e.occurred_at, s.model, s.effort, sum(s.steps), sum(s.input), sum(s.output),
    sum(s.cache_read), sum(s.cache_write), sum(s.wte), sum(s.compactions)
FROM task_spend AS s JOIN machine_events AS e ON e.id = s.machine_event_id
WHERE e.task_id IS NOT NULL
GROUP BY e.task_id, e.occurred_at, s.model, s.effort
"""


def downgrade() -> None:
    db = op.get_bind()
    op.create_table(
        "stays",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("machine", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("entered_at", sa.Float(), nullable=False),
        sa.Column("seconds", sa.Float(), nullable=True),
        sa.Column("reconstructed", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("spend", sa.JSON(none_as_null=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_stays_task_id_tasks",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_id", "machine", "entered_at"),
    )
    op.create_table(
        "point_spend",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("at", sa.Float(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("effort", sa.String(), nullable=False),
        sa.Column("steps", sa.Integer(), nullable=False),
        sa.Column("input", sa.Integer(), nullable=False),
        sa.Column("output", sa.Integer(), nullable=False),
        sa.Column("cache_read", sa.Integer(), nullable=False),
        sa.Column("cache_write", sa.Integer(), nullable=False),
        sa.Column("wte", sa.Float(), nullable=False),
        sa.Column("compactions", sa.Integer(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_point_spend_task_id_tasks",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_id", "at", "model", "effort"),
    )
    stays = [
        {"id": str(uuid.uuid7()), "task": task, "machine": machine, "state": state, "at": at, "seconds": seconds}
        for task, machine, state, at, seconds in db.execute(sa.text(_STAYS_BACK))
    ]
    if stays:
        db.execute(sa.text(_STAYS_WRITE), stays)
    db.execute(sa.text(_POINTS_BACK))
    op.drop_table("task_spend")
