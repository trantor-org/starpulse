"""Store each task key as a label, a number and a subtask part, which triggers hold equal to `tasks.key`.

The number's leading zeros are their own column, so every key is spelled again and `007` is the number 7. A writer gives
the key and its parts, and the store refuses two that differ; given the parts alone, it derives the key. The release
before this one gives the key alone, before and after this revision runs under it, so a key written that way is split into
the parts. A key that does not split, or two of one label and number, stop the migration before it writes anything.
`tasks.key` stays a plain column: SQLite answers no read of a generated one from an index alone.

Revision ID: c7e1a4d9b2f6
Revises: f5a9c3e7b1d4
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7e1a4d9b2f6"
down_revision: str | tuple[str, ...] | None = "f5a9c3e7b1d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The shape `contracts.tasks.keys.key_parts` splits, frozen here: label, leading zeros, number and subtask part.
_KEY_SHAPE = re.compile(r"(.+)-(0*)(0|[1-9][0-9]{0,17})((?:\.[0-9]+)*)")
_UNIQUE = "ux_tasks_key_parts"


def _split(key: str) -> tuple[str, str, str, str]:
    """The SQL of the label, leading zeros, number and subtask part of the key `key` names."""
    head = f"rtrim({key}, '0123456789.')"  # the label and its hyphen
    rest = f"substr({key}, length({head}) + 1)"
    dot = f"instr({rest} || '.', '.')"
    digits = f"substr({rest}, 1, {dot} - 1)"
    number = f"CAST({digits} AS INTEGER)"
    return (
        f"substr({head}, 1, length({head}) - 1)",
        f"substr({digits}, 1, length({digits}) - length({number}))",
        number,
        f"substr({rest}, {dot})",
    )


_LABEL, _ZEROS, _NUMBER, _SUFFIX = _split('NEW."key"')
_DERIVED = "NEW.key_label || '-' || NEW.key_zeros || NEW.key_number || NEW.key_suffix"
_DERIVE = f'UPDATE tasks SET "key" = {_DERIVED} WHERE id = NEW.id'
_TAKE_PARTS = (
    f"SELECT RAISE(ABORT, 'a task key is <label>-<number>') "
    f"WHERE {_LABEL} = '' OR NEW.\"key\" IS NOT {_LABEL} || '-' || {_ZEROS} || {_NUMBER} || {_SUFFIX} "
    f"OR length({_NUMBER}) > 18 OR {_SUFFIX} GLOB '*.' OR {_SUFFIX} GLOB '*..*'; "
    f"UPDATE tasks SET key_label = {_LABEL}, key_zeros = {_ZEROS}, key_number = {_NUMBER}, key_suffix = {_SUFFIX} "
    f"WHERE id = NEW.id"
)
_TRIGGERS = {
    "tg_tasks_insert_splits_key": f"AFTER INSERT ON tasks WHEN NEW.key_label = '' BEGIN {_TAKE_PARTS}; END",
    "tg_tasks_insert_derives_key": (
        f"AFTER INSERT ON tasks WHEN NEW.key_label != '' AND NEW.\"key\" IS NOT {_DERIVED} BEGIN "
        f"SELECT RAISE(ABORT, 'a task key and its parts differ') WHERE NEW.\"key\" != ''; {_DERIVE}; END"
    ),
    "tg_tasks_parts_derive_key": (
        f'AFTER UPDATE OF key_label, key_zeros, key_number, key_suffix ON tasks WHEN NEW."key" IS NOT {_DERIVED} '
        f"BEGIN {_DERIVE}; END"
    ),
    "tg_tasks_key_splits": f'AFTER UPDATE OF "key" ON tasks WHEN NEW."key" IS NOT {_DERIVED} BEGIN {_TAKE_PARTS}; END',
}


def upgrade() -> None:
    db = op.get_bind()
    unsplit, named = [], {}
    for task, key in db.execute(sa.text('SELECT id, "key" FROM tasks ORDER BY "key"')).all():
        if (found := _KEY_SHAPE.fullmatch(key)) is None:
            unsplit.append(f"{key} ({task})")
            continue
        label, _, number, suffix = found.groups()
        named.setdefault((label.lower(), number, suffix), []).append(f"{key} ({task})")
    colliding = [" and ".join(tasks) for tasks in named.values() if len(tasks) > 1]
    if unsplit or colliding:
        raise ValueError(
            f"task keys that are not <label>-<number>: {', '.join(unsplit) or 'none'}; "
            f"keys of one label and number: {'; '.join(colliding) or 'none'}. Change them, then migrate again."
        )
    op.add_column("tasks", sa.Column("key_label", sa.String, nullable=False, server_default=""))
    op.add_column("tasks", sa.Column("key_zeros", sa.String, nullable=False, server_default=""))
    op.add_column("tasks", sa.Column("key_number", sa.Integer, nullable=False, server_default="0"))
    op.add_column("tasks", sa.Column("key_suffix", sa.String, nullable=False, server_default=""))
    label, zeros, number, suffix = _split('"key"')
    db.exec_driver_sql(
        f"UPDATE tasks SET key_label = {label}, key_zeros = {zeros}, key_number = {number}, key_suffix = {suffix}"
    )
    # partial: a row given its key alone holds no parts until its trigger splits it
    db.exec_driver_sql(
        f"CREATE UNIQUE INDEX {_UNIQUE} ON tasks (lower(key_label), key_number, key_suffix) WHERE key_label != ''"
    )
    for name, body in _TRIGGERS.items():
        db.exec_driver_sql(f"CREATE TRIGGER {name} {body}")


def downgrade() -> None:
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER {name}")
    op.execute(f"DROP INDEX {_UNIQUE}")
    for column in ("key_suffix", "key_number", "key_zeros", "key_label"):
        op.drop_column("tasks", column)
