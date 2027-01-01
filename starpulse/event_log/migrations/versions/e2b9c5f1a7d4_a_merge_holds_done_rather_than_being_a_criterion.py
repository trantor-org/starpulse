"""Hold a task from done until its work merges, instead of giving it an acceptance criterion a merge meets.

A board with a governing policy that adds a `pull-request` `PR_MERGED` criterion: those bindings leave it (a policy
left with none is archived), a `merge-gate` policy holds the same tasks with an `await_merge` binding, and, where the
policy was on, each open task loses the criteria it added and the word criteria of the same text. A task whose merge
criterion was struck, and so was excused from the merge, takes the `no-pull-request` label the hold leaves out. Finished
and archived tasks keep their criteria, and every kept criterion keeps its number, check and evidence. A board with no
such policy is left as it is. The removed rows are kept in two tables of their own, from which a downgrade puts them
back beside the policies.

Revision ID: e2b9c5f1a7d4
Revises: a8c4e2f9b1d7
"""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import uuid7

import sqlalchemy as sa
from alembic import op

revision: str = "e2b9c5f1a7d4"
down_revision: str | tuple[str, ...] | None = "a8c4e2f9b1d7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
#: The release before cannot read an `await_merge` binding, so a deploy stops its workers for this step.
renames_or_drops = True

_GATE = "merge-gate"
#: A held task is told this name, so it says how a task with nothing to deliver is excused.
_GATE_BINDING = (
    "a task that ships code is done only once its pull requests merged; one that ships none takes the label "
    "no-pull-request"
)
_EXEMPT = "no-pull-request"
_BY = "starpulse/migration"
_REASON = f"replaced by the {_GATE} policy: a merge is no acceptance criterion"
_STRIKE = "~~"
_POLICIES = sa.table(
    "policies",
    sa.column("id", sa.String),
    sa.column("name", sa.String),
    sa.column("hash", sa.String),
    sa.column("archive_reason", sa.Text),
    sa.column("created_by", sa.String),
    sa.column("updated_by", sa.String),
)
_VERSIONS = sa.table(
    "policy_versions",
    sa.column("id", sa.String),
    sa.column("policy_id", sa.String),
    sa.column("hash", sa.String),
    sa.column("document", sa.JSON),
    sa.column("created_on", sa.DateTime),
)
_POLICY_STATES = sa.table(
    "policy_states",
    sa.column("id", sa.String),
    sa.column("policy_id", sa.String),
    sa.column("binding", sa.String),
    sa.column("end", sa.String),
    sa.column("machine_state_id", sa.String),
)
_DONE_STATES = sa.text(
    'SELECT s.id, s."key" FROM machine_states s JOIN machines m ON m.id = s.machine_id '
    "WHERE m.name = 'board' AND s.role = 'done' ORDER BY s.\"key\""
)
#: The criteria of open tasks a merge meets, and the word ones, which a text then picks from.
_OPEN_CRITERIA = sa.text(
    "SELECT c.id, c.task_id, c.text, c.proof, c.machine, c.event FROM task_criteria c "
    "JOIN tasks t ON t.id = c.task_id WHERE t.completed_on IS NULL AND t.archived_on IS NULL AND c.kind = 'ac' "
    "AND (c.proof = 'word' OR (c.proof = 'event' AND c.machine = 'pull-request' AND c.event = 'PR_MERGED')) "
    "ORDER BY c.task_id, c.n"
)
#: A removed criterion takes every wait of its dependency with it: the task then waits on the whole of it.
_WAITERS = (
    "SELECT d.task_id FROM task_wait_criteria w JOIN task_waits d ON d.id = w.task_wait_id "
    "WHERE w.task_criterion_id IN (SELECT value FROM json_each(:criteria))"
)
_DROP_WAITS = sa.text(
    "DELETE FROM task_wait_criteria WHERE task_wait_id IN (SELECT task_wait_id FROM task_wait_criteria "
    "WHERE task_criterion_id IN (SELECT value FROM json_each(:criteria)))"
)
_DROP = sa.text("DELETE FROM task_criteria WHERE id IN (SELECT value FROM json_each(:criteria))")
#: The rows the upgrade removes, kept only for a downgrade to put back; `compared` leaves them out of the drift check.
_KEPT = "merge_criteria_removed"
_KEPT_WAITS = "merge_wait_criteria_removed"
_KEEP = (
    sa.text(
        f"CREATE TABLE {_KEPT} AS SELECT * FROM task_criteria WHERE id IN (SELECT value FROM json_each(:criteria))"
    ),
    sa.text(
        f"CREATE TABLE {_KEPT_WAITS} AS SELECT * FROM task_wait_criteria WHERE task_wait_id IN (SELECT task_wait_id "
        "FROM task_wait_criteria WHERE task_criterion_id IN (SELECT value FROM json_each(:criteria)))"
    ),
)
_TAKEN = sa.text("SELECT n FROM task_criteria WHERE task_id = :task_id AND kind = :kind")
#: A wait linked anew since the upgrade keeps what it names now.
_RELINK = sa.text(
    f"INSERT INTO task_wait_criteria SELECT * FROM {_KEPT_WAITS} k WHERE k.task_wait_id IN (SELECT id FROM task_waits) "
    "AND k.task_criterion_id IN (SELECT id FROM task_criteria) "
    "AND k.task_wait_id NOT IN (SELECT task_wait_id FROM task_wait_criteria)"
)
_EXCUSE = sa.text(
    f"UPDATE tasks SET labels = json_insert(labels, '$[#]', '{_EXEMPT}') "
    "WHERE id IN (SELECT value FROM json_each(:tasks)) "
    f"AND NOT EXISTS (SELECT 1 FROM json_each(tasks.labels) l WHERE l.value = '{_EXEMPT}')"
)
_TOUCH = sa.text(
    "UPDATE tasks SET version = version + 1, seq = (SELECT max(seq) FROM tasks) + 1 "
    "WHERE id IN (SELECT value FROM json_each(:tasks))"
)


def _adds_a_merge(binding: Mapping[str, Any]) -> bool:
    action = binding.get("action") or {}
    return (action.get("kind"), action.get("machine"), action.get("event")) == (
        "add_criterion",
        "pull-request",
        "PR_MERGED",
    )


def _of_the_task(block: Mapping[str, Any]) -> bool:
    """Whether `block` tests the task's own fields, its status excepted, which is all a hold may test."""
    if "subject" in block:
        return block["subject"] == "task" and block["field"] != "status"
    return all(_of_the_task(part) for parts in block.values() if isinstance(parts, list) for part in parts)


def _hold(condition: Mapping[str, Any] | None) -> dict[str, Any]:
    """The condition of a hold over the tasks `condition` gave the criterion, those excused from a merge left out. A part a
    hold cannot test is dropped, which holds more tasks, never fewer."""
    parts = [] if condition is None else condition.get("all", [condition])
    excused = {"none": [{"subject": "task", "field": "labels", "op": "has", "value": _EXEMPT}]}
    return {"all": [*(part for part in parts if _of_the_task(part)), excused]}


def _governing(db: sa.Connection) -> dict[str, tuple[str, dict[str, Any]]]:
    """Each governing policy's name and document, by its id."""
    held = {}
    rows = sa.select(_POLICIES.c.id, _POLICIES.c.name, _POLICIES.c.hash).where(_POLICIES.c.hash.is_not(None))
    for policy, name, digest in db.execute(rows.order_by(_POLICIES.c.name)).all():
        query = sa.select(_VERSIONS.c.document).where(_VERSIONS.c.policy_id == policy, _VERSIONS.c.hash == digest)
        if document := db.execute(query.order_by(_VERSIONS.c.id.desc()).limit(1)).scalar():
            held[policy] = name, document
    return held


def _write(db: sa.Connection, policy: str, document: Mapping[str, Any]) -> None:
    """Make `document` the governing version of `policy`."""
    # the hash a write of this document takes, so the owner's next apply of the same one changes nothing
    digest = sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    written = datetime.now(UTC).replace(tzinfo=None)
    row = {"id": str(uuid7()), "policy_id": policy, "hash": digest, "document": dict(document), "created_on": written}
    db.execute(_VERSIONS.insert().values(row))
    kept = {"hash": digest, "archive_reason": None, "updated_by": _BY}
    db.execute(_POLICIES.update().where(_POLICIES.c.id == policy).values(kept))


def _gate(db: sa.Connection, done: Sequence[Any], conditions: list[dict[str, Any]], on: bool) -> None:
    """Write the `merge-gate` policy holding `conditions` on the moves into the `done` states, beside what it holds."""
    into = {"point": "transition", "machine": "board", "to": done[0].key}
    policy = db.execute(sa.select(_POLICIES.c.id).where(_POLICIES.c.name == _GATE)).scalar()
    held = _governing(db).get(policy) if policy else None
    document = held[1] if held else {"name": _GATE, "on": on, "bindings": []}
    added = [
        {
            "name": _GATE_BINDING if at == 0 else f"{_GATE_BINDING} ({at + 1})",
            "hook": into,
            "condition": condition,
            "action": {"kind": "await_merge"},
        }
        for at, condition in enumerate(conditions)
    ]
    if policy is None:
        policy = str(uuid7())
        row = {"id": policy, "name": _GATE, "created_by": _BY, "updated_by": _BY}
        db.execute(_POLICIES.insert().values(row))
    _write(db, policy, {**document, "on": on, "bindings": [*document["bindings"], *added]})
    for binding in added:
        for state in done:
            row = {"id": str(uuid7()), "policy_id": policy, "binding": binding["name"], "end": "to"}
            db.execute(_POLICY_STATES.insert().values(row | {"machine_state_id": state.id}))


def _remove(db: sa.Connection, texts: set[str]) -> None:
    """Take from each open task the merge criteria of `texts` and the word criteria that repeat them."""
    struck = tuple(f"{_STRIKE}{text}{_STRIKE}" for text in texts)
    gone: list[str] = []
    excused: set[str] = set()
    standing: set[str] = set()
    touched: set[str] = set()
    for row in db.execute(_OPEN_CRITERIA).all():
        if not (row.text in texts or row.text.startswith(struck)):
            continue
        gone.append(row.id)
        touched.add(row.task_id)
        if row.text.startswith(struck):
            excused.add(row.task_id)
        elif row.proof == "event":
            standing.add(row.task_id)
    if not gone:
        return
    criteria = {"criteria": json.dumps(gone)}
    touched.update(db.execute(sa.text(_WAITERS), criteria).scalars())
    for keep in _KEEP:
        db.execute(keep, criteria)
    db.execute(_DROP_WAITS, criteria)
    db.execute(_DROP, criteria)
    # a struck word copy beside a merge criterion that still stood excused nothing
    db.execute(_EXCUSE, {"tasks": json.dumps(sorted(excused - standing))})
    db.execute(_TOUCH, {"tasks": json.dumps(sorted(touched))})


def _restore(db: sa.Connection) -> None:
    """Put back each removed row, a criterion taking the next number where one added since holds its own."""
    if not sa.inspect(db).has_table(_KEPT):
        return
    rows = db.execute(
        sa.text(f"SELECT * FROM {_KEPT} WHERE task_id IN (SELECT id FROM tasks) ORDER BY task_id, kind, n")
    )
    touched: set[str] = set()
    for row in [dict(row) for row in rows.mappings()]:
        taken = set(db.execute(_TAKEN, row).scalars())
        if row["n"] in taken:
            row["n"] = max(taken) + 1
        columns = ", ".join(row), ", ".join(f":{column}" for column in row)
        db.execute(sa.text(f"INSERT INTO task_criteria ({columns[0]}) VALUES ({columns[1]})"), row)
        touched.add(row["task_id"])
    db.execute(_RELINK)
    db.execute(_TOUCH, {"tasks": json.dumps(sorted(touched))})
    for table in (_KEPT, _KEPT_WAITS):
        db.execute(sa.text(f"DROP TABLE {table}"))


def upgrade() -> None:
    db = op.get_bind()
    sources = {
        policy: (name, document)
        for policy, (name, document) in _governing(db).items()
        if any(map(_adds_a_merge, document["bindings"]))
    }
    if not sources or not (done := db.execute(_DONE_STATES).all()):
        return  # with no done state to hold, the criteria stay what keeps a task out of it
    on = False
    texts: set[str] = set()
    conditions: list[dict[str, Any]] = []
    for policy, (_, document) in sources.items():
        on = on or bool(document.get("on"))
        for binding in filter(_adds_a_merge, document["bindings"]):
            texts.add(binding["action"]["text"])
            if (condition := _hold(binding.get("condition"))) not in conditions:
                conditions.append(condition)
        kept = [binding for binding in document["bindings"] if not _adds_a_merge(binding)]
        if kept:
            _write(db, policy, {**document, "bindings": kept})
        else:
            archived = {"hash": None, "archive_reason": _REASON, "updated_by": _BY}
            db.execute(_POLICIES.update().where(_POLICIES.c.id == policy).values(archived))
        dropped = [binding["name"] for binding in document["bindings"] if _adds_a_merge(binding)]
        db.execute(
            _POLICY_STATES.delete().where(_POLICY_STATES.c.policy_id == policy, _POLICY_STATES.c.binding.in_(dropped))
        )
    _gate(db, done, conditions, on)
    if on:  # an off policy's tasks keep their criteria, which an off hold would not stand in for
        _remove(db, texts)


def downgrade() -> None:
    db = op.get_bind()
    _restore(db)
    gate = db.execute(sa.select(_POLICIES.c.id, _POLICIES.c.created_by).where(_POLICIES.c.name == _GATE)).first()
    if gate is None or gate.created_by != _BY:
        return
    db.execute(_POLICY_STATES.delete().where(_POLICY_STATES.c.policy_id == gate.id))
    db.execute(_VERSIONS.delete().where(_VERSIONS.c.policy_id == gate.id))
    db.execute(_POLICIES.delete().where(_POLICIES.c.id == gate.id))
    rows = sa.select(_POLICIES.c.id).where(_POLICIES.c.updated_by == _BY)
    for policy in db.execute(rows).scalars().all():
        query = sa.select(_VERSIONS.c.hash, _VERSIONS.c.document).where(_VERSIONS.c.policy_id == policy)
        for version in db.execute(query.order_by(_VERSIONS.c.id.desc())):
            if any(map(_adds_a_merge, version.document["bindings"])):
                restored = {"hash": version.hash, "archive_reason": None}
                db.execute(_POLICIES.update().where(_POLICIES.c.id == policy).values(restored))
                break
