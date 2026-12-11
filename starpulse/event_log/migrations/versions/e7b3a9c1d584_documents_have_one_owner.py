"""Each document has one owner: `doc_index` becomes `documents`, owned by a task or a milestone, and the lists that cited docs go.

A doc is owned by exactly one task or one milestone, and goes with it. The rules, in order, give each doc its owner:

1. a doc a milestone's `specs` cites is owned by the first milestone (by number) citing it;
2. a doc whose title names a task that exists (a working note) is owned by that task;
3. a doc a task's `documentation` cites is owned by the first task (by `seq`) citing it.

A task's `documentation` then holds only the entries that name no doc (an ADR or repo path). A task that cited a doc another
owns, other than its own milestone's spec, keeps the citation as a line of its description; a citation of its own
milestone's spec, or of a doc it owns, is dropped. `milestones.specs` is dropped. A doc the rules give no owner is deleted
with its row, on the operator's word: its file stays on disk, which `starpulse doc-index` lists and removes.
A type outside the closed set is stored as `other`.

Downgrade recreates `doc_index`, `milestones.specs` and each task's `documentation` entries from `documents`, so a
citation the upgrade moved to a description is not restored.

Revision ID: e7b3a9c1d584
Revises: c4e8a1b7d3f9
"""

import json
import re
from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "e7b3a9c1d584"
down_revision: str | tuple[str, ...] | None = "c4e8a1b7d3f9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_TYPES = ("specification", "guide", "readme", "postmortem", "other")
_DOC_ID = re.compile(r"(doc-\d+)(?!\S)")
_BOARD_DOC = re.compile(r"(?:^|/)board/(?:archive/)?docs/(?:[^/]+/)?(doc-\d+)(?: - [^/]*|\.[^/]*)?$")
_TASK = re.compile(r"[A-Za-z][A-Za-z0-9]*-\d+")  # any key shape: a match counts only when a task holds that key


def _doc(entry: str) -> str:
    """The id of the board doc a link names, empty for any other link."""
    link = entry.strip()
    found = _DOC_ID.match(link) or _BOARD_DOC.search(str(PurePosixPath(link)))
    return found.group(1) if found else ""


def _number(key: str) -> int:
    return int(re.sub(r"\D", "", key) or 0)


def _list(raw: Any) -> list[str]:
    value = json.loads(raw) if isinstance(raw, str) else raw
    return [item for item in value or [] if isinstance(item, str)]


def _owners(db: sa.Connection, docs: dict[str, list[Any]]) -> dict[str, tuple[str, str]]:
    """Each doc id's owner as ("milestone" | "task", the owner's UUID), by the rules in the module docstring."""
    owners: dict[str, tuple[str, str]] = {}
    milestones = sorted(
        db.execute(sa.text("SELECT id, key, specs FROM milestones")).all(), key=lambda row: _number(row.key)
    )
    for milestone in milestones:
        for spec in _list(milestone.specs):
            if (doc := _doc(spec)) in docs:
                owners.setdefault(doc, ("milestone", milestone.id))
    held = {row.key: row.id for row in db.execute(sa.text('SELECT "key", id FROM tasks'))}
    for doc, rows in docs.items():
        if doc not in owners and (named := next((name for name in _TASK.findall(rows[0].title) if name in held), None)):
            owners[doc] = ("task", held[named])
    for task in db.execute(sa.text("SELECT id, documentation FROM tasks ORDER BY seq")):
        for entry in _list(task.documentation):
            if (doc := _doc(entry)) in docs:
                owners.setdefault(doc, ("task", task.id))
    return owners


def upgrade() -> None:
    db = op.get_bind()
    op.create_table(
        "documents",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("key", sa.String, nullable=False),
        sa.Column("path", sa.String, nullable=False, unique=True),
        sa.Column("title", sa.String, nullable=False),
        sa.Column("type", sa.String, nullable=False),
        sa.Column("names", sa.String, nullable=True),
        sa.Column(
            "task_id", sa.String, sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
        ),
        sa.Column("milestone_id", sa.String, sa.ForeignKey("milestones.id", ondelete="CASCADE")),
        sa.CheckConstraint(f"type IN ({', '.join(map(repr, _TYPES))})", name="ck_documents_type"),
        sa.CheckConstraint("(task_id IS NULL) != (milestone_id IS NULL)", name="ck_documents_owner"),
    )
    op.create_index("ix_documents_key", "documents", ["key"])
    op.create_index("ix_documents_task", "documents", ["task_id"])
    op.create_index("ix_documents_milestone", "documents", ["milestone_id"])

    docs: dict[str, list[Any]] = {}
    for row in db.execute(sa.text("SELECT id, path, key, title, type, names FROM doc_index ORDER BY path")):
        docs.setdefault(row.key, []).append(row)
    owners = _owners(db, docs)
    for doc, rows in docs.items():
        if doc in owners:
            kind, owner = owners[doc]
            for row in rows:
                db.execute(
                    sa.text(
                        "INSERT INTO documents (id, key, path, title, type, names, task_id, milestone_id) "
                        "VALUES (:id, :key, :path, :title, :type, :names, :task, :milestone)"
                    ),
                    {
                        "id": row.id, "key": row.key, "path": row.path, "title": row.title, "names": row.names,
                        "type": row.type if row.type in _TYPES else "other",
                        "task": owner if kind == "task" else None, "milestone": owner if kind == "milestone" else None,
                    },
                )  # fmt: skip
    _release_citations(db, docs, owners)
    op.drop_table("doc_index")
    op.execute("ALTER TABLE milestones DROP COLUMN specs")


def _release_citations(db: sa.Connection, docs: dict[str, list[Any]], owners: dict[str, tuple[str, str]]) -> None:
    """Keep in each task's `documentation` only what names no owned doc, and say in its description what it cited that
    another owner holds."""
    keys = {row.id: row.key for row in db.execute(sa.text('SELECT id, "key" FROM tasks'))}
    milestone_keys = {row.id: row.key for row in db.execute(sa.text("SELECT id, key FROM milestones"))}
    for task in db.execute(sa.text("SELECT id, documentation, description, milestone_id FROM tasks")).all():
        entries = _list(task.documentation)
        cited = [doc for entry in entries if (doc := _doc(entry)) in docs]
        if not cited:
            continue
        lines = []
        for doc in dict.fromkeys(cited):
            owner = owners.get(doc)
            if owner is None:
                continue  # its rows are gone with it
            kind, owner_id = owner
            if (kind, owner_id) == ("task", task.id) or (kind == "milestone" and owner_id == task.milestone_id):
                continue
            lines.append(f"- {doc}, owned by {keys[owner_id] if kind == 'task' else milestone_keys[owner_id]}")
        description = task.description
        if lines:
            description = "\n\n".join(
                filter(None, [description.rstrip(), "Documentation owned elsewhere:\n" + "\n".join(lines)])
            )
        kept = [entry for entry in entries if _doc(entry) not in docs]
        db.execute(
            sa.text("UPDATE tasks SET documentation = :kept, description = :description WHERE id = :id"),
            {"kept": json.dumps(kept), "description": description, "id": task.id},
        )


def downgrade() -> None:
    db = op.get_bind()
    op.create_table(
        "doc_index",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("path", sa.String, nullable=False, unique=True),
        sa.Column("key", sa.String, nullable=False),
        sa.Column("title", sa.String, nullable=False),
        sa.Column("type", sa.String, nullable=False),
        sa.Column("names", sa.String, nullable=True),
    )
    op.create_index("ix_doc_index_key", "doc_index", ["key"])
    op.execute(
        "INSERT INTO doc_index (id, path, key, title, type, names) SELECT id, path, key, title, type, names FROM documents"
    )
    op.execute("ALTER TABLE milestones ADD COLUMN specs JSON NOT NULL DEFAULT '[]'")
    for owner, table in (("milestone_id", "milestones"), ("task_id", "tasks")):
        field = "specs" if table == "milestones" else "documentation"
        owned: dict[str, list[str]] = {}
        for row in db.execute(
            sa.text(f"SELECT {owner} AS owner, key FROM documents WHERE {owner} IS NOT NULL ORDER BY path")
        ):
            if row.key not in owned.setdefault(row.owner, []):
                owned[row.owner].append(row.key)
        for held, keys in owned.items():
            keys.sort(key=_number)
            then = _list(db.execute(sa.text(f"SELECT {field} FROM {table} WHERE id = :id"), {"id": held}).scalar())
            db.execute(
                sa.text(f"UPDATE {table} SET {field} = :value WHERE id = :id"),
                {"value": json.dumps([*keys, *then]), "id": held},
            )
    op.drop_table("documents")
    with op.batch_alter_table("milestones", recreate="always") as batch:  # the column held no default before
        batch.alter_column("specs", server_default=None)
