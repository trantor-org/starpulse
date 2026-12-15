"""`machine_events` and `machine_tasks` name their machine, state and version by foreign key, and every machine is
a `machines` row spelled one way.

A machine's name is its lowercase kebab-case spelling (`in-progress`, `review-fix`): a store that holds `InProgress`
beside the `in-progress` its history was written under keeps one row, the id the older spelling had. A row of the three
tables names its machine by `machine_id`, its state by `state_id` (held to a state of that machine) and the version it
was recorded under by `machine_version_id`, and the text columns go. A state a history row names that no stored version
of its machine declares (or only under an alias, as `completed` for `done`) points at the row the alias names, else at a
row of its own with no role, which a version that declares it later takes over. `machine_versions` and `machine_active`
name their machine by `machine_id`. `machine_tasks` says whether its subject is a `task` (named by `task_id`, which
goes with the task) or a `run` (named by `run`); `machine_events.task_id` goes with its task too, and a row naming a
task no row holds keeps the name as its `run`.

A downgrade restores the text columns from the rows they pointed at, in the spelling this revision gave the names.

Revision ID: b7d2e5a9c134
Revises: d5a9c3e7b1f2
"""

import json
import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Connection

revision: str = "b7d2e5a9c134"
down_revision: str | tuple[str, ...] | None = "d5a9c3e7b1f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_ROLES = "role IN ('initial', 'final', 'ready', 'working', 'review', 'attention', 'done')"
#: A machine whose stored name is no spelling of the one its file goes by.
_RENAMED = {"DependencyUpdateInvestigation": "dependency-update-review"}
_WORDS = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|[_\s]+")


def canonical(name: str) -> str:
    """`name` as the machine is spelled from now on: lowercase words joined by `-`."""
    return _RENAMED.get(name) or _WORDS.sub("-", name).lower()


def _spellings(documents: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """The key each state of `documents` goes by under every name it was written as: its key, its label or an alias, in
    any case."""
    names: dict[str, str] = {}
    for document in documents:
        for key, body in document.get("states", {}).items():
            body = body or {}
            for spelled in (key, key.replace("_", " "), body.get("label", key), *body.get("aliases", ())):
                names.setdefault(str(spelled).casefold(), key)
    return names


def _columns(bind: Connection, table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(table)}


def _merge(bind: Connection, duplicate: str, kept: str) -> None:
    """Fold the machine row `duplicate` into `kept`: a state it shares a key with points at the state of `kept` wherever
    one is named, the others move to `kept`."""
    held = dict(bind.exec_driver_sql("SELECT key, id FROM machine_states WHERE machine_id = ?", (kept,)).all())
    named = [("policy_states", "machine_state_id"), ("tasks", "state_id"), ("tasks", "previous_id")]
    for key, state in bind.exec_driver_sql(
        "SELECT key, id FROM machine_states WHERE machine_id = ?", (duplicate,)
    ).all():
        if key in held:
            for table, column in named:
                if column in _columns(bind, table):
                    bind.exec_driver_sql(
                        f'UPDATE "{table}" SET "{column}" = ? WHERE "{column}" = ?', (held[key], state)
                    )
            bind.exec_driver_sql("DELETE FROM machine_states WHERE id = ?", (state,))
        else:
            bind.exec_driver_sql("UPDATE machine_states SET machine_id = ? WHERE id = ?", (kept, state))
    bind.exec_driver_sql("DELETE FROM machines WHERE id = ?", (duplicate,))


def _plan(bind: Connection) -> None:
    """Register every machine and state the history names, as the temporary tables `_machine_map` (old name, id) and
    `_state_map` (machine id, old state, id) the rebuilds join."""
    rows = bind.exec_driver_sql("SELECT id, name FROM machines").all()
    held = {name: id_ for id_, name in rows}
    for table in ("machine_versions", "machine_active", "machine_events", "machine_tasks"):
        if "machine" in _columns(bind, table):
            held.update(
                {
                    name: None
                    for (name,) in bind.exec_driver_sql(f'SELECT DISTINCT machine FROM "{table}"')
                    if name not in held
                }
            )
    ids: dict[str, str] = {}
    for name, id_ in sorted(
        held.items(), key=lambda item: (item[0] in _RENAMED, item[0] != canonical(item[0]), item[0])
    ):
        if id_ is not None:
            ids.setdefault(canonical(name), id_)
    for id_, name in rows:
        if id_ == ids[canonical(name)]:
            bind.exec_driver_sql("UPDATE machines SET name = ? WHERE id = ?", (canonical(name), id_))
        else:  # a second spelling of one machine: its states join the first's, and the row goes
            _merge(bind, id_, ids[canonical(name)])
    bind.exec_driver_sql("CREATE TEMP TABLE _machine_map (old TEXT PRIMARY KEY, id TEXT NOT NULL)")
    for name in held:
        if canonical(name) not in ids:
            ids[canonical(name)] = str(uuid.uuid7())
            bind.exec_driver_sql(
                "INSERT INTO machines (id, name) VALUES (?, ?)", (ids[canonical(name)], canonical(name))
            )
        bind.exec_driver_sql("INSERT INTO _machine_map VALUES (?, ?)", (name, ids[canonical(name)]))

    documents: dict[str, list[Mapping[str, Any]]] = {}
    for machine, document in bind.exec_driver_sql("SELECT machine, document FROM machine_versions ORDER BY created_at"):
        found = json.loads(document) if isinstance(document, str) else document
        if isinstance(found, dict):
            documents.setdefault(ids[canonical(machine)], []).append(found)
    keys: dict[str, set[str]] = {}
    for machine_id, key in bind.exec_driver_sql("SELECT machine_id, key FROM machine_states"):
        keys.setdefault(machine_id, set()).add(key)
    bind.exec_driver_sql(
        "CREATE TEMP TABLE _state_map (machine_id TEXT, old TEXT, id TEXT NOT NULL, PRIMARY KEY (machine_id, old))"
    )
    named: set[tuple[str, str]] = set()
    for table in ("machine_events", "machine_tasks"):
        named.update(
            (ids[canonical(machine)], state)
            for machine, state in bind.exec_driver_sql(
                f'SELECT DISTINCT machine, state FROM "{table}" WHERE state IS NOT NULL'  # noqa: S608
            )
        )
    spelled = {machine_id: _spellings(found) for machine_id, found in documents.items()}
    for machine_id, state in sorted(named):
        held_keys = keys.setdefault(machine_id, set())
        key = state if state in held_keys else spelled.get(machine_id, {}).get(state.casefold(), state)
        if key not in held_keys:
            held_keys.add(key)
            bind.exec_driver_sql(
                "INSERT INTO machine_states (id, machine_id, key, role) VALUES (?, ?, ?, NULL)",
                (str(uuid.uuid7()), machine_id, key),
            )
        bind.exec_driver_sql(
            "INSERT INTO _state_map SELECT ?, ?, id FROM machine_states WHERE machine_id = ? AND key = ?",
            (machine_id, state, machine_id, key),
        )


def _swap(table: str) -> None:
    """Replace `table` with `<table>_new`, keeping the name the tables that point at it use."""
    op.execute(f'DROP TABLE "{table}"')
    op.execute(f'ALTER TABLE "{table}_new" RENAME TO "{table}"')


def _constraints() -> list[sa.schema.SchemaItem]:
    return [
        sa.ForeignKeyConstraint(["machine_id"], ["machines.id"]),
        sa.ForeignKeyConstraint(
            ["machine_id", "state_id"],
            ["machine_states.machine_id", "machine_states.id"],
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["machine_id", "machine_version_id"], ["machine_versions.machine_id", "machine_versions.id"]
        ),
    ]


def _rebuild_registry() -> None:
    op.create_table(
        "machine_states_new",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("machine_id", sa.String(36), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("role", sa.String()),
        sa.CheckConstraint(_ROLES, name="ck_machine_states_role"),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["machine_id"], ["machines.id"]),
        sa.UniqueConstraint("machine_id", "key", name="uq_machine_states_key"),
        sa.UniqueConstraint("machine_id", "id", name="uq_machine_states_machine_id_id"),
    )
    op.execute("INSERT INTO machine_states_new SELECT id, machine_id, key, role FROM machine_states")
    _swap("machine_states")
    op.create_table(
        "machine_versions_new",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("hash", sa.String(), nullable=False),
        sa.Column("machine_id", sa.String(36), nullable=False),
        sa.Column("document", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("hash"),
        sa.ForeignKeyConstraint(["machine_id"], ["machines.id"]),
        sa.UniqueConstraint("machine_id", "id", name="uq_machine_versions_machine_id_id"),
    )
    op.execute(
        "INSERT INTO machine_versions_new (id, hash, machine_id, document, created_at) "
        "SELECT v.id, v.hash, m.id, v.document, v.created_at FROM machine_versions v JOIN _machine_map m ON m.old = "
        "coalesce((SELECT a.machine FROM machine_active a WHERE a.machine_version_id = v.id "
        "ORDER BY a.activated_at DESC, a.id LIMIT 1), v.machine)"  # a version belongs to the machine active at it
    )
    op.execute("CREATE TEMP TABLE _active AS SELECT * FROM machine_active")
    _swap("machine_versions")
    op.drop_table("machine_active")
    op.create_table(
        "machine_active",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("machine_id", sa.String(36), nullable=False),
        sa.Column("machine_version_id", sa.String(), nullable=False),
        sa.Column("activated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("machine_id"),
        sa.ForeignKeyConstraint(["machine_id"], ["machines.id"]),
        sa.ForeignKeyConstraint(
            ["machine_id", "machine_version_id"], ["machine_versions.machine_id", "machine_versions.id"]
        ),
    )
    op.execute(
        "INSERT INTO machine_active (id, machine_id, machine_version_id, activated_at) "
        "SELECT a.id, m.id, a.machine_version_id, a.activated_at FROM _active a JOIN _machine_map m ON m.old = a.machine"
        " JOIN machine_versions v ON v.id = a.machine_version_id AND v.machine_id = m.id"  # not one another machine holds
        " WHERE a.id = (SELECT b.id FROM _active b JOIN _machine_map n ON n.old = b.machine WHERE n.id = m.id"
        " ORDER BY b.activated_at DESC, b.id LIMIT 1)"  # two spellings of a machine keep the one activated last
    )
    op.execute("DROP TABLE _active")


def _rebuild_history() -> None:
    for index in ("task_id", "run", "machine"):
        op.drop_index(f"ix_machine_events_{index}", table_name="machine_events")
    op.create_table(
        "machine_events_new",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("run", sa.String()),
        sa.Column("machine_id", sa.String(36), nullable=False),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("actor", sa.String()),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("sha", sa.String()),
        sa.Column("task_id", sa.String()),
        sa.Column("state_id", sa.String(36)),
        sa.Column("machine_version_id", sa.String()),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("seq"),
        sa.UniqueConstraint("event_id"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        *_constraints(),
    )
    op.execute(
        "INSERT INTO machine_events_new (id, seq, event_id, run, machine_id, event, actor, occurred_at, sha, task_id,"
        " state_id, machine_version_id) "
        "SELECT e.id, e.seq, e.event_id, CASE WHEN e.task_id IS NOT NULL AND t.id IS NULL THEN coalesce(e.run, e.task_id) ELSE e.run END,"
        " m.id, e.event, e.actor, e.occurred_at, e.sha, t.id, s.id, v.id "
        "FROM machine_events e JOIN _machine_map m ON m.old = e.machine "
        "LEFT JOIN tasks t ON t.id = e.task_id "
        "LEFT JOIN _state_map s ON s.machine_id = m.id AND s.old = e.state "
        "LEFT JOIN machine_versions v ON v.machine_id = m.id AND v.hash = e.machine_version"
    )
    _swap("machine_events")
    op.create_index("ix_machine_events_task_id", "machine_events", ["task_id", "machine_id", "occurred_at"])
    op.create_index("ix_machine_events_run", "machine_events", ["run", "machine_id", "occurred_at"])
    op.create_index("ix_machine_events_machine", "machine_events", ["machine_id", "occurred_at"])

    for index in ("machine_active", "active", "task_id"):
        op.drop_index(f"ix_machine_tasks_{index}", table_name="machine_tasks")
    op.create_table(
        "machine_tasks_new",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("machine_id", sa.String(36), nullable=False),
        sa.Column("state_id", sa.String(36), nullable=False),
        sa.Column("machine_version_id", sa.String()),
        sa.Column("steps", sa.Integer(), nullable=False),
        sa.Column("trail", sa.Text(), nullable=False),
        sa.Column("step_data", sa.JSON(none_as_null=True)),
        sa.Column("active_at", sa.DateTime(), nullable=False),
        sa.Column("subject_kind", sa.String(), nullable=False),
        sa.Column("task_id", sa.String()),
        sa.Column("run", sa.String()),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        sa.CheckConstraint(
            "(subject_kind = 'task' AND task_id IS NOT NULL AND run IS NULL)"
            " OR (subject_kind = 'run' AND run IS NOT NULL AND task_id IS NULL)",
            name="ck_machine_tasks_subject",
        ),
        *_constraints(),
        sa.UniqueConstraint("machine_id", "task_id"),
        sa.UniqueConstraint("machine_id", "run"),
    )
    op.execute(
        "INSERT INTO machine_tasks_new (id, machine_id, state_id, steps, trail, step_data, active_at,"
        " subject_kind, task_id, run) "
        "SELECT mt.id, m.id, s.id, mt.steps, mt.trail, mt.step_data, mt.active_at,"
        " CASE WHEN t.id IS NULL THEN 'run' ELSE 'task' END, t.id, CASE WHEN t.id IS NULL THEN mt.task_id END "
        "FROM machine_tasks mt JOIN _machine_map m ON m.old = mt.machine "
        "JOIN _state_map s ON s.machine_id = m.id AND s.old = mt.state "
        "LEFT JOIN tasks t ON t.id = mt.task_id"
    )
    _swap("machine_tasks")
    op.create_index("ix_machine_tasks_machine_active", "machine_tasks", ["machine_id", "active_at"])
    op.create_index("ix_machine_tasks_active", "machine_tasks", ["active_at"])
    op.create_index(
        "ix_machine_tasks_task_id", "machine_tasks", ["task_id"], sqlite_where=sa.text("task_id IS NOT NULL")
    )


def upgrade() -> None:
    bind = op.get_bind()
    _plan(bind)
    _rebuild_registry()
    _rebuild_history()
    op.execute("DROP TABLE _state_map")
    op.execute("DROP TABLE _machine_map")


def _restore_history() -> None:
    for index in ("task_id", "run", "machine"):
        op.drop_index(f"ix_machine_events_{index}", table_name="machine_events")
    op.create_table(
        "machine_events_new",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("run", sa.String()),
        sa.Column("machine", sa.String(), nullable=False),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("actor", sa.String()),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("sha", sa.String()),
        sa.Column("task_id", sa.String()),
        sa.Column("state", sa.String()),
        sa.Column("machine_version", sa.String()),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("seq"),
        sa.UniqueConstraint("event_id"),
    )
    op.execute(
        "INSERT INTO machine_events_new (id, seq, event_id, run, machine, event, actor, occurred_at, sha, task_id,"
        " state, machine_version) "
        "SELECT e.id, e.seq, e.event_id, e.run, m.name, e.event, e.actor, e.occurred_at, e.sha, e.task_id, s.key, v.hash "
        "FROM machine_events e JOIN machines m ON m.id = e.machine_id "
        "LEFT JOIN machine_states s ON s.id = e.state_id LEFT JOIN machine_versions v ON v.id = e.machine_version_id"
    )
    _swap("machine_events")
    op.create_index("ix_machine_events_task_id", "machine_events", ["task_id", "machine", "occurred_at"])
    op.create_index("ix_machine_events_run", "machine_events", ["run", "machine", "occurred_at"])
    op.create_index("ix_machine_events_machine", "machine_events", ["machine", "occurred_at"])

    for index in ("machine_active", "active", "task_id"):
        op.drop_index(f"ix_machine_tasks_{index}", table_name="machine_tasks")
    op.create_table(
        "machine_tasks_new",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("machine", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("steps", sa.Integer(), nullable=False),
        sa.Column("trail", sa.Text(), nullable=False),
        sa.Column("step_data", sa.JSON(none_as_null=True)),
        sa.Column("active_at", sa.DateTime(), nullable=False),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("machine", "task_id"),
    )
    op.execute(
        "INSERT INTO machine_tasks_new (id, machine, state, steps, trail, step_data, active_at, task_id) "
        "SELECT mt.id, m.name, s.key, mt.steps, mt.trail, mt.step_data, mt.active_at, coalesce(mt.task_id, mt.run) "
        "FROM machine_tasks mt JOIN machines m ON m.id = mt.machine_id JOIN machine_states s ON s.id = mt.state_id"
    )
    _swap("machine_tasks")
    op.create_index("ix_machine_tasks_machine_active", "machine_tasks", ["machine", "active_at"])
    op.create_index("ix_machine_tasks_active", "machine_tasks", ["active_at"])
    op.create_index("ix_machine_tasks_task_id", "machine_tasks", ["task_id"])


def _restore_registry() -> None:
    op.create_table(
        "machine_versions_new",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("hash", sa.String(), nullable=False),
        sa.Column("machine", sa.String(), nullable=False),
        sa.Column("document", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("hash"),
    )
    op.execute(
        "INSERT INTO machine_versions_new (id, hash, machine, document, created_at) "
        "SELECT v.id, v.hash, m.name, v.document, v.created_at FROM machine_versions v JOIN machines m ON m.id = v.machine_id"
    )
    op.execute(
        "CREATE TEMP TABLE _active AS SELECT a.id, m.name AS machine, a.machine_version_id, a.activated_at "
        "FROM machine_active a JOIN machines m ON m.id = a.machine_id"
    )
    op.drop_table("machine_active")
    _swap("machine_versions")
    op.create_table(
        "machine_active",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("machine", sa.String(), nullable=False),
        sa.Column("machine_version_id", sa.String(), nullable=False),
        sa.Column("activated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("machine"),
        sa.ForeignKeyConstraint(["machine_version_id"], ["machine_versions.id"]),
    )
    op.execute("INSERT INTO machine_active SELECT * FROM _active")
    op.execute("DROP TABLE _active")
    op.create_table(
        "machine_states_new",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("machine_id", sa.String(36), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("role", sa.String()),
        sa.CheckConstraint(_ROLES, name="ck_machine_states_role"),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["machine_id"], ["machines.id"]),
        sa.UniqueConstraint("machine_id", "key", name="uq_machine_states_key"),
    )
    op.execute("INSERT INTO machine_states_new SELECT id, machine_id, key, role FROM machine_states")
    _swap("machine_states")


def downgrade() -> None:
    _restore_history()
    _restore_registry()
