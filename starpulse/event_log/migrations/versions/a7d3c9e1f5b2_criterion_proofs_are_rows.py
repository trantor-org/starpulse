"""Rename `task_criteria` to `task_acceptance_criteria`, move what proves each criterion to a `task_proofs` row, and
move each pushback out of `tasks.start_criteria` into a criterion with a `PUSHBACK` proof.

A Definition of Done item still stored, which the release before wrote of a task file it imported, becomes a criterion
numbered after those its Task holds, as `c8d3a6f1b9e5` made the ones of its time. Only such a Task reads differently, and
only it changes version. The release before this one reads the old table, so the
rename is marked: a rollback runs `downgrade`, which fills the table and the column again from the rows.

Revision ID: a7d3c9e1f5b2
Revises: a4e9c2f7b1d8
"""

import json
from collections.abc import Callable, Sequence
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import sqlalchemy as sa
from alembic import op

revision: str = "a7d3c9e1f5b2"
down_revision: str | tuple[str, ...] | None = "a4e9c2f7b1d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_KINDS = "('event', 'milestone')"
_DONE = """SELECT c.id, c.task_id AS task, c.text, c.checked, t.completed_on IS NOT NULL AS finished,
    row_number() OVER (PARTITION BY c.task_id ORDER BY c.n)
    + (SELECT coalesce(max(held.n), 0) FROM task_criteria held WHERE held.task_id = c.task_id AND held.kind = 'ac') AS n
    FROM task_criteria c JOIN tasks t ON t.id = c.task_id WHERE c.kind = 'dod'"""
_NUMBER = sa.text("UPDATE task_criteria SET kind = 'ac', n = :n, text = :text WHERE id = :id")
_TOUCH = sa.text("UPDATE tasks SET version = version + 1, seq = (SELECT max(seq) FROM tasks) + 1 WHERE id = :task")
#: The Start Criteria of each Task holding a pushback as it reads them, each wait's entry back at its place.
_READ = """SELECT t.id, CASE WHEN NOT EXISTS (SELECT 1 FROM task_waits w WHERE w.task_id = t.id
    AND w.depends_on_task_id IS NULL) THEN t.start_criteria ELSE
    (SELECT json_group_array(json(entry) ORDER BY slot, kept, n) FROM (
    SELECT w.entry AS entry, w.n - row_number() OVER (ORDER BY w.n) + 1 AS slot, 0 AS kept, w.n AS n
    FROM task_waits w WHERE w.task_id = t.id AND w.depends_on_task_id IS NULL UNION ALL
    SELECT value, row_number() OVER (ORDER BY key) - 1, 1, key FROM json_each(t.start_criteria))) END
    FROM tasks t WHERE EXISTS (SELECT 1 FROM json_each(t.start_criteria) WHERE type = 'object' AND value ->> 'kind' = 'pushback')"""
_PROOFS = """INSERT INTO task_proofs (id, task_acceptance_criterion_id, n, type, met, evidence, machine, event, place,
    entry) VALUES (:id, :criterion, 1, :type, :met, :evidence, :machine, :event, :place, :entry)"""
_STORE = sa.text("UPDATE tasks SET start_criteria = :held WHERE id = :task")


_RENAME = "ALTER TABLE task_wait_criteria RENAME COLUMN {} TO {}"


def upgrade() -> None:
    db = op.get_bind()
    _number_done_items(db)
    held = db.execute(
        sa.text("SELECT id, checked, evidence, upper(replace(proof, '-', '_')), machine, event FROM task_criteria")
    ).all()
    _rebuild("task_criteria", "task_acceptance_criteria", _new_table, "SELECT id, task_id, n, text")
    op.execute(_RENAME.format("task_criterion_id", "task_acceptance_criterion_id"))
    op.create_table(
        "task_proofs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "task_acceptance_criterion_id",
            sa.String(),
            sa.ForeignKey("task_acceptance_criteria.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("met", sa.Boolean(create_constraint=False), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("machine", sa.String(), nullable=False, server_default=""),
        sa.Column("event", sa.String(), nullable=False, server_default=""),
        sa.Column("place", sa.Integer(), nullable=True),
        sa.Column("entry", sa.JSON(), nullable=True),
        sa.CheckConstraint("type IN ('WORD', 'EVENT', 'SIGN_OFF', 'PUSHBACK')", name="ck_task_proofs_type"),
        sa.UniqueConstraint("task_acceptance_criterion_id", "n"),
    )
    proofs = [
        {"id": _id("task_proofs", criterion), "criterion": criterion, "type": type_, "met": met, "evidence": evidence}
        | {"machine": machine, "event": event, "place": None, "entry": None}
        for criterion, met, evidence, type_, machine, event in held
    ]
    if proofs:
        db.execute(sa.text(_PROOFS), proofs)
    _move_pushbacks(db)


def _number_done_items(db: sa.Connection) -> None:
    items = db.execute(sa.text(_DONE)).all()
    if not items:
        return
    moved = [
        {"id": item.id, "n": item.n, "text": _struck(item.text) if item.finished and not item.checked else item.text}
        for item in items
    ]
    db.execute(_NUMBER, moved)
    db.execute(_TOUCH, [{"task": task} for task in sorted({item.task for item in items})])


def _struck(text: str) -> str:
    """The open item of a finished Task, struck, as every criterion of a finished Task is met or struck."""
    if text.lstrip().startswith("~~"):  # struck before, with its own reason
        return text
    # a strike marks one span, so the marks the text holds go
    return f"~~{text.replace('~~', '').strip()}~~ open when the task finished"


def _id(table: str, *old: str) -> str:
    """The id of a row filled from the rows `old` names, the same on every run."""
    return str(uuid5(NAMESPACE_URL, ":".join((table, *old))))


def _rebuild(old: str, new: str, create: Callable[[str], None], rows: str) -> None:
    """Replace the table `old` with the one `create` makes, named `new`, holding what `rows` selects from it. The rename
    comes first: SQLite then points `task_wait_criteria` at `new`, whatever table holds that name after."""
    op.rename_table(old, new)
    create(f"_rebuilt_{new}")
    op.execute(f"INSERT INTO _rebuilt_{new} {rows} FROM {new} AS c")
    op.drop_table(new)
    op.rename_table(f"_rebuilt_{new}", new)


def _task() -> sa.Column[Any]:
    return sa.Column("task_id", sa.String(), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False)


def _new_table(name: str) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.String(), primary_key=True),
        _task(),
        sa.Column("n", sa.Integer(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.UniqueConstraint("task_id", "n"),
    )


def _old_table(name: str) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.String(), primary_key=True),
        _task(),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("checked", sa.Boolean(create_constraint=False), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.UniqueConstraint("task_id", "kind", "n"),
        sa.CheckConstraint("kind IN ('ac', 'dod')", name="ck_task_criteria_kind"),
    )
    # added as `c3f8a1d6e9b4` adds them: its downgrade drops `proof`, which SQLite refuses under a table's own check
    op.execute(
        f"ALTER TABLE {name} ADD COLUMN proof VARCHAR DEFAULT 'word' NOT NULL "
        "CONSTRAINT ck_task_criteria_proof CHECK (proof IN ('word', 'event', 'sign-off'))"
    )
    op.execute(f"ALTER TABLE {name} ADD COLUMN machine VARCHAR DEFAULT '' NOT NULL")
    op.execute(f"ALTER TABLE {name} ADD COLUMN event VARCHAR DEFAULT '' NOT NULL")


def _move_pushbacks(db: sa.Connection) -> None:
    for task, read in db.execute(sa.text(_READ)).all():
        criteria, proofs = [], []
        for place, entry in enumerate(json.loads(read)):
            if entry["kind"] != "pushback":
                continue
            criterion = _id("task_acceptance_criteria", task, entry["id"])
            criteria.append({"id": criterion, "task": task, "text": entry["subject"]})
            proofs.append(
                {
                    "id": _id("task_proofs", criterion),
                    "criterion": criterion,
                    "type": "PUSHBACK",
                    "met": bool(entry.get("met")),
                }
                | {"evidence": entry.get("evidence", ""), "machine": "", "event": "", "place": place}
                | {"entry": _text(entry)}
            )
        db.execute(
            sa.text("INSERT INTO task_acceptance_criteria (id, task_id, n, text) VALUES (:id, :task, NULL, :text)"),
            criteria,
        )
        db.execute(sa.text(_PROOFS), proofs)
        column = db.execute(sa.text("SELECT start_criteria FROM tasks WHERE id = :task"), {"task": task}).scalar_one()
        kept = [each for each in json.loads(column) if each["kind"] != "pushback"]
        db.execute(_STORE, {"held": _text(kept), "task": task})


def _text(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def downgrade() -> None:
    db = op.get_bind()
    _restore_pushbacks(db)
    op.execute(_RENAME.format("task_acceptance_criterion_id", "task_criterion_id"))
    first = "(SELECT id FROM task_proofs WHERE task_acceptance_criterion_id = c.id ORDER BY n LIMIT 1)"
    proof = "(SELECT {} FROM task_proofs WHERE id = " + first + ")"
    rows = (
        "SELECT id, task_id, 'ac', n, text, "
        "NOT EXISTS (SELECT 1 FROM task_proofs AS u WHERE u.task_acceptance_criterion_id = c.id AND NOT u.met), "
        f"{proof.format('evidence')}, {proof.format("lower(replace(type, '_', '-'))")}, "
        f"{proof.format('machine')}, {proof.format('event')}"
    )
    _rebuild("task_acceptance_criteria", "task_criteria", _old_table, rows)
    op.drop_table("task_proofs")


def _restore_pushbacks(db: sa.Connection) -> None:
    """Put each pushback back in its Task's column at its place, the waits ahead of it not counted, and drop its rows."""
    found = db.execute(
        sa.text(
            "SELECT c.task_id, c.text, p.met, p.place, p.entry FROM task_acceptance_criteria AS c "
            "JOIN task_proofs AS p ON p.task_acceptance_criterion_id = c.id WHERE c.n IS NULL ORDER BY c.task_id, p.place"
        )
    ).all()
    columns: dict[str, list] = {}
    for task, words, met, place, entry in found:
        if task not in columns:
            held = db.execute(sa.text("SELECT start_criteria FROM tasks WHERE id = :task"), {"task": task})
            columns[task] = json.loads(held.scalar_one())
        restored = json.loads(entry) | {"subject": words}
        if met or "met" in restored:
            restored["met"] = bool(met)
        waits = db.execute(
            sa.text(f"SELECT count(*) FROM task_waits WHERE task_id = :task AND kind IN {_KINDS} AND n < :place"),
            {"task": task, "place": place},
        ).scalar_one()
        columns[task].insert(place - waits, restored)
    for task, held in columns.items():
        db.execute(_STORE, {"held": _text(held), "task": task})
    # by hand: a migration runs with foreign keys off, so nothing cascades
    op.execute(
        "DELETE FROM task_proofs WHERE task_acceptance_criterion_id IN (SELECT id FROM task_acceptance_criteria WHERE n IS NULL)"
    )
    op.execute("DELETE FROM task_acceptance_criteria WHERE n IS NULL")
