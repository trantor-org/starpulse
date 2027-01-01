"""Leave every stored task source a `producer:key`, or none.

The first rule of `[store] source_rules` whose expression takes the whole of a source gives its producer and key. A
source no rule takes is kept when it already reads `producer:key`, and an incident's name `incident.<topic>.<key>`
becomes `incident:<topic>.<key>`, on its owner task, its record and the waits on it. Any other text is where a task came
from, not a deduplication key: it is added to the end of the task's description as a `Provenance: <text>` line, fenced so
that no section of the description reads it as one of its items, and the source is cleared.

Each rewritten task keeps what it held under one key of its memory, from which a rollback restores what still holds the
rewritten value; a value written since keeps its text, save an incident's, which reads `incident.<topic>.<key>` again.

Revision ID: a8c4e2f9b1d7
Revises: b8d4f1a6c3e9
"""

import hashlib
import re
from collections.abc import Sequence
from functools import partial

import sqlalchemy as sa
from alembic import context, op

revision: str = "a8c4e2f9b1d7"
down_revision: str | tuple[str, ...] | None = "b8d4f1a6c3e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
# a release from before reads none of the new forms: its workers stop for the rewrite, and a rollback past it runs `downgrade`
renames_or_drops = True

_KEPT = re.compile(r"[a-z][a-z0-9-]*:[a-z0-9][a-z0-9._-]*")
_WORD = re.compile(r"[a-z0-9][a-z0-9._-]*")
_INCIDENT = re.compile(r"incident\.([A-Za-z0-9_-]+\.[A-Za-z0-9._-]+)")
_FENCE = re.compile(r"\s*(```+(?=[^`]*$)|~~~+)(.*)")
#: The `actor_memory` key under which a rewritten task keeps each value it held beside the one written over it.
_BEFORE = "source_before"


def _key(identifier: str) -> str:
    """`identifier` as a source key: lower-cased, or its digest when it holds a character a key may not."""
    if _WORD.fullmatch(lowered := identifier.lower()):
        return lowered
    return f"sha256-{hashlib.sha256(identifier.encode()).hexdigest()[:24]}"


def _converted(source: str, rules: Sequence[tuple[str, str, str]]) -> str | None:
    """The `producer:key` of `source`, None when it is no key; each of `rules` is `(match, producer, key)`."""
    for match, producer, key in rules:
        if found := re.fullmatch(match, source):
            return f"{producer}:{_key(found.expand(key) or 'default')}"
    if incident := _INCIDENT.fullmatch(source):
        source = f"incident:{incident[1].lower()}"
    return source if _KEPT.fullmatch(source) else None


def _open_fence(text: str) -> str:
    """The run of the code fence `text` leaves open, empty when it leaves none."""
    opening = ""
    for line in text.splitlines():
        if found := _FENCE.match(line):
            if not opening:
                opening = found[1]
            elif found[1].startswith(opening) and not found[2].strip():
                opening = ""
    return opening


def _provenance(description: str, source: str) -> str:
    """What is added to `description` to say where its task came from."""
    fence = "~" * (max([2, *map(len, re.findall("~+", source))]) + 1)
    block = f"{fence}\nProvenance: {source}\n{fence}"
    if opening := _open_fence(description):
        return f"\n{opening}\n\n{block}"
    return f"\n\n{block}" if description else block


def _tables() -> tuple[sa.TableClause, sa.TableClause]:
    tasks = sa.table(
        "tasks",
        sa.column("id", sa.String()),
        sa.column("key", sa.String()),
        sa.column("source", sa.String()),
        sa.column("description", sa.Text()),
        sa.column("actor_memory", sa.JSON()),
        sa.column("completed_on", sa.String()),
        sa.column("archived_on", sa.String()),
    )
    waits = sa.table(
        "task_waits",
        sa.column("task_id", sa.String()),
        sa.column("depends_on_task_id", sa.String()),
        sa.column("source", sa.String()),
    )
    return tasks, waits


def _write(db: sa.Connection, tasks: sa.TableClause, changed: list[dict[str, object]]) -> None:
    if changed:
        db.execute(sa.update(tasks).where(tasks.c.id == sa.bindparam("row")), changed)


def _write_wait(db: sa.Connection, waits: sa.TableClause, task: str, owner: str, held: str, source: str) -> None:
    """Set the `source` of `task`'s wait on `owner` that holds `held`."""
    named = (waits.c.task_id == task) & (waits.c.depends_on_task_id == owner) & (waits.c.source == held)
    db.execute(sa.update(waits).where(named).values(source=source))


def upgrade() -> None:
    db = op.get_bind()
    tasks, waits = _tables()
    converted = partial(_converted, rules=context.config.attributes.get("source_rules", ()))
    waited: dict[str, dict[str, list[str]]] = {}
    for task, owner, old in db.execute(sa.select(waits).where(waits.c.source.is_not(None))).all():
        if (new := converted(old)) and new != old:
            waited.setdefault(task, {})[owner] = [old, new]
            _write_wait(db, waits, task, owner, old, new)
    changed: list[dict[str, object]] = []
    open_by_new: dict[str, dict[str, str]] = {}
    for row in db.execute(sa.select(tasks).order_by(tasks.c.key)).mappings():
        source, description, memory = row["source"], row["description"], row["actor_memory"]
        before: dict[str, object] = {}
        if source:
            new = converted(source)
            if new and row["completed_on"] is None and row["archived_on"] is None:
                open_by_new.setdefault(new, {})[source] = row["key"]
            if new != source:
                before["source"] = [source, new]
                if new is None and f"Provenance: {source}" not in description.splitlines():
                    before["appended"] = added = _provenance(description, source)
                    description += added
                source = new
        incident = memory.get("incident")
        if incident and (named := converted(incident["source"])) and named != incident["source"]:
            before["incident"] = [incident["source"], named]
            memory = {**memory, "incident": {**incident, "source": named}}
        if held := waited.get(row["id"]):
            before["waits"] = held
        if before:
            memory = {**memory, _BEFORE: before}
            changed.append({"row": row["id"], "source": source, "description": description, "actor_memory": memory})
    if collisions := {new: sorted(held.values()) for new, held in open_by_new.items() if len(held) > 1}:
        raise RuntimeError(f"open tasks whose sources would become one: {collisions}; change all but one of each")
    _write(db, tasks, changed)


def _former(source: str, keys: dict[str, str]) -> str:
    """`source` as the release before looks it up: an incident is `incident.<topic>.<key>`, a task key in it as stored."""
    if not source.startswith("incident:"):
        return source
    topic, _, key = source.removeprefix("incident:").partition(".")
    return f"incident.{topic}.{keys.get(key, key)}"


def downgrade() -> None:
    db = op.get_bind()
    tasks, waits = _tables()
    keys = {key.lower(): key for key in db.execute(sa.select(tasks.c.key)).scalars()}
    changed: list[dict[str, object]] = []
    for row in db.execute(sa.select(tasks)).mappings().all():
        source, description, memory = row["source"], row["description"], dict(row["actor_memory"])
        before = memory.pop(_BEFORE, {})
        # a value written since the upgrade is kept, and so is the line that still says where its task came from
        if (held := before.get("source")) and source == held[1]:
            source = held[0]
            if added := before.get("appended"):
                head, _, tail = description.rpartition(added)
                description = head + tail
        incident = memory.get("incident")
        if (held := before.get("incident")) and incident and incident["source"] == held[1]:
            memory["incident"] = {**incident, "source": held[0]}
        for owner, (old, new) in before.get("waits", {}).items():
            _write_wait(db, waits, row["id"], owner, new, old)
        if source:
            source = _former(source, keys)
        if incident := memory.get("incident"):
            memory["incident"] = {**incident, "source": _former(incident["source"], keys)}
        if (source, description, memory) != (row["source"], row["description"], row["actor_memory"]):
            changed.append({"row": row["id"], "source": source, "description": description, "actor_memory": memory})
    _write(db, tasks, changed)
    for task, owner, held in db.execute(sa.select(waits).where(waits.c.source.like("incident:%"))).all():
        _write_wait(db, waits, task, owner, held, _former(held, keys))
