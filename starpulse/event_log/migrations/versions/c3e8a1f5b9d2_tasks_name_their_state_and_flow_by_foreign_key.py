"""A task names its lane, previous lane and working flow by foreign key, and a state row holds the label a person reads.

`machine_states` gains `label`, the label its machine's active version declares for the key, else the key. `tasks.state_id`
and `previous_id` become foreign keys to `machine_states`, `phase_id` and `substate_id` take the place of `phase` and
`substate`, and `skill_id`, a foreign key to `machines`, takes the place of `skill`; the `state`, `previous`, `phase`,
`substate` and `skill` columns go. A task whose lane no row names, or whose text names a state its machine's active version
does not declare (by key, label or alias), points at a row of its own made for the text, with no role, which a version
that declares the state later takes over.

A downgrade restores the text columns from the rows they pointed at: the lane as its label.

Revision ID: c3e8a1f5b9d2
Revises: b7d2e5a9c134
"""

import json
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Connection

revision: str = "c3e8a1f5b9d2"
down_revision: str | tuple[str, ...] | None = "b7d2e5a9c134"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_BOARD = "board"
_ROLES = "role IN ('initial', 'final', 'ready', 'working', 'review', 'attention', 'done')"
_FOREIGN_KEYS = (
    "\tCONSTRAINT fk_tasks_state FOREIGN KEY(state_id) REFERENCES machine_states (id) DEFERRABLE INITIALLY DEFERRED, \n"
    "\tCONSTRAINT fk_tasks_previous FOREIGN KEY(previous_id) REFERENCES machine_states (id) DEFERRABLE INITIALLY DEFERRED, \n"
    "\tCONSTRAINT fk_tasks_phase FOREIGN KEY(phase_id) REFERENCES machine_states (id) DEFERRABLE INITIALLY DEFERRED, \n"
    "\tCONSTRAINT fk_tasks_substate FOREIGN KEY(substate_id) REFERENCES machine_states (id) DEFERRABLE INITIALLY DEFERRED, \n"
    "\tCONSTRAINT fk_tasks_skill FOREIGN KEY(skill_id) REFERENCES machines (id)"
)
_TEXT = "\tphase VARCHAR, \n\tsubstate VARCHAR, \n\tskill VARCHAR, \n"
_IDS = "\tphase_id VARCHAR(36), \n\tsubstate_id VARCHAR(36), \n\tskill_id VARCHAR(36), \n"
_STATE, _PREVIOUS = "\tstate VARCHAR NOT NULL, \n", "\tprevious VARCHAR DEFAULT ('') NOT NULL, \n"
_TYPE, _PRS = "\ttype VARCHAR NOT NULL, \n", "\tprs JSON DEFAULT '[]' NOT NULL, \n"
_NOTHING = re.compile(r"[-_\s]+")


def _once(ddl: str, old: str, new: str) -> str:
    assert ddl.count(old) == 1, f"tasks is not declared as this revision expects: {old!r}"
    return ddl.replace(old, new)


def _plain(name: str) -> str:
    return _NOTHING.sub("", name).lower()


def _document(raw: Any) -> Mapping[str, Any]:
    found = json.loads(raw) if isinstance(raw, str) else raw
    return found if isinstance(found, dict) else {}


def _rebuild(bind: Connection, ddl_of: Callable[[str], str], source: Mapping[str, str]) -> None:
    """Replace `tasks` with a table of the DDL `ddl_of` makes of its own, each column read from `source`'s expression, else
    from itself, and its indexes made again as they were."""
    ddl = bind.execute(sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tasks'")).scalar_one()
    kept = [
        sql
        for (sql,) in bind.execute(
            sa.text(
                "SELECT sql FROM sqlite_master WHERE tbl_name = 'tasks' AND type IN ('index', 'trigger') AND sql IS NOT NULL"
            )
        )
    ]
    renamed = re.sub(r'^CREATE TABLE "?tasks"?', 'CREATE TABLE "tasks__rebuilt"', ddl_of(ddl), count=1)
    op.execute(sa.text(renamed))
    columns = [row[1] for row in bind.execute(sa.text('PRAGMA table_info("tasks__rebuilt")'))]
    picked = ", ".join(source.get(name, f'"{name}"') for name in columns)
    named = ", ".join(f'"{name}"' for name in columns)
    op.execute(sa.text(f'INSERT INTO "tasks__rebuilt" ({named}) SELECT {picked} FROM tasks'))  # noqa: S608
    op.execute(sa.text("DROP TABLE tasks"))
    op.execute(sa.text('ALTER TABLE "tasks__rebuilt" RENAME TO tasks'))
    for sql in kept:
        op.execute(sa.text(sql))


def _rebuild_states(*, labelled: bool) -> None:
    """Make `machine_states` again, with a `label` column when `labelled`, each label its key."""
    op.create_table(
        "machine_states_new",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("machine_id", sa.String(36), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        *([sa.Column("label", sa.String(), nullable=False)] if labelled else []),
        sa.Column("role", sa.String()),
        sa.CheckConstraint(_ROLES, name="ck_machine_states_role"),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["machine_id"], ["machines.id"]),
        sa.UniqueConstraint("machine_id", "key", name="uq_machine_states_key"),
        sa.UniqueConstraint("machine_id", "id", name="uq_machine_states_machine_id_id"),
    )
    held, picked = ("label, role", "key, role") if labelled else ("role", "role")
    op.execute(
        f"INSERT INTO machine_states_new (id, machine_id, key, {held}) SELECT id, machine_id, key, {picked} FROM machine_states"
    )
    op.execute("DROP TABLE machine_states")
    op.execute("ALTER TABLE machine_states_new RENAME TO machine_states")


def _active(bind: Connection) -> dict[str, Mapping[str, Any]]:
    """The document of each machine's active version, by machine id."""
    return {
        machine: _document(raw)
        for machine, raw in bind.exec_driver_sql(
            "SELECT a.machine_id, v.document FROM machine_active a JOIN machine_versions v ON v.id = a.machine_version_id"
        )
    }


def _labels(bind: Connection, documents: Mapping[str, Mapping[str, Any]]) -> None:
    """Give each state row the label its machine's active version declares for it, else its key."""
    for state, machine, key in bind.exec_driver_sql("SELECT id, machine_id, key FROM machine_states").all():
        body = documents.get(machine, {}).get("states", {}).get(key) or {}
        bind.exec_driver_sql("UPDATE machine_states SET label = ? WHERE id = ?", (body.get("label", key), state))


class _Lanes:
    """The id of the state row of the board machine each lane text names, making a row for a text none names."""

    def __init__(self, bind: Connection, documents: Mapping[str, Mapping[str, Any]]) -> None:
        self._bind = bind
        self.machine = bind.exec_driver_sql("SELECT id FROM machines WHERE name = ?", (_BOARD,)).scalar()
        self._ids = {
            key: state
            for key, state in bind.exec_driver_sql(
                "SELECT key, id FROM machine_states WHERE machine_id = ?", (self.machine,)
            ).all()
        }
        self.every = {state for (state,) in bind.exec_driver_sql("SELECT id FROM machine_states").all()}
        self._names = {key.casefold(): state for key, state in self._ids.items()}
        for key, body in (documents.get(self.machine, {}).get("states") or {}).items():
            body = body or {}
            if key not in self._ids:
                continue
            for spelled in (key, key.replace("_", " "), body.get("label", key), *body.get("aliases", ())):
                self._names.setdefault(str(spelled).casefold(), self._ids[key])

    def of(self, text: str, held: str | None) -> str | None:
        if held in self.every:
            return held
        if not text:
            return None
        if found := self._names.get(text.casefold()):
            return found
        if self.machine is None:  # a store whose board has never been drawn: the machine is a row of its own from now
            self.machine = str(uuid.uuid7())
            self._bind.exec_driver_sql("INSERT INTO machines (id, name) VALUES (?, ?)", (self.machine, _BOARD))
        state = str(uuid.uuid7())
        self._bind.exec_driver_sql(
            "INSERT INTO machine_states (id, machine_id, key, label, role) VALUES (?, ?, ?, ?, NULL)",
            (state, self.machine, text, text),
        )
        self.every.add(state)
        self._names[text.casefold()] = self._ids[text] = state
        return state


def _flow(bind: Connection, documents: Mapping[str, Mapping[str, Any]], board: str | None) -> Callable[..., tuple]:
    """A function of a task's `phase`, `substate` and `skill` texts giving the ids of the rows that name them, each None
    where none does: the phase is a state of the machine the board's first submachine link names, the substate a state of
    the skill's machine."""
    machines = {_plain(name): id_ for id_, name in bind.exec_driver_sql("SELECT id, name FROM machines")}
    links = documents.get(board, {}).get("submachines") or [{}]
    inner = machines.get(_plain(links[0].get("machine", "")))
    states = {
        (machine, key): state
        for state, machine, key in bind.exec_driver_sql("SELECT id, machine_id, key FROM machine_states")
    }

    def ids(phase: str | None, substate: str | None, skill: str | None) -> tuple[str | None, str | None, str | None]:
        flow = machines.get(_plain(skill)) if skill else None
        return states.get((inner, phase)), states.get((flow, substate)), flow

    return ids


def upgrade() -> None:
    bind = op.get_bind()
    _rebuild_states(labelled=True)
    documents = _active(bind)
    _labels(bind, documents)
    lanes = _Lanes(bind, documents)
    flow = _flow(bind, documents, lanes.machine)
    op.execute(
        "CREATE TEMP TABLE _task_refs (task TEXT PRIMARY KEY, state_id TEXT, previous_id TEXT, phase_id TEXT,"
        " substate_id TEXT, skill_id TEXT)"
    )
    held = bind.exec_driver_sql(
        "SELECT id, state, state_id, previous, previous_id, phase, substate, skill FROM tasks"
    ).all()
    for task, state, state_id, previous, previous_id, phase, substate, skill in held:
        bind.exec_driver_sql(
            "INSERT INTO _task_refs VALUES (?, ?, ?, ?, ?, ?)",
            (task, lanes.of(state, state_id), lanes.of(previous, previous_id), *flow(phase, substate, skill)),
        )

    def ddl(sql: str) -> str:
        sql = _once(sql, _STATE, "")
        sql = _once(sql, _PREVIOUS, "")
        sql = _once(sql, _TEXT, _IDS)
        return sql.rstrip().removesuffix(")").rstrip() + ", \n" + _FOREIGN_KEYS + "\n)"

    refs = {
        column: f'(SELECT r.{column} FROM _task_refs AS r WHERE r.task = tasks."id")'
        for column in ("state_id", "previous_id", "phase_id", "substate_id", "skill_id")
    }
    _rebuild(bind, ddl, refs)
    op.execute("DROP TABLE _task_refs")


def downgrade() -> None:
    bind = op.get_bind()

    def label(column: str) -> str:
        return f"coalesce((SELECT s.label FROM machine_states AS s WHERE s.id = tasks.{column}), '')"

    def ddl(sql: str) -> str:
        sql = _once(sql, ", \n" + _FOREIGN_KEYS, "")
        sql = _once(sql, _IDS, _TEXT)
        sql = _once(sql, _TYPE, _TYPE + _STATE)
        return _once(sql, _PRS, _PRS + _PREVIOUS)

    _rebuild(
        bind,
        ddl,
        {
            "state": label("state_id"),
            "previous": label("previous_id"),
            "phase": "(SELECT s.key FROM machine_states AS s WHERE s.id = tasks.phase_id)",
            "substate": "(SELECT s.key FROM machine_states AS s WHERE s.id = tasks.substate_id)",
            "skill": "(SELECT m.name FROM machines AS m WHERE m.id = tasks.skill_id)",
        },
    )
    _rebuild_states(labelled=False)
