"""Each entry of a task's `references` and `documentation` and of a milestone's `adrs` is also a document of its parent.

A path, a URL or a board doc's id is one `reference`, a task key the reference to that task's page, and a parent with an
entry that is plain text gets one `other` document, whose text is read off the lists. Their rows lie under
`docs/listed/` and have no file. The release before would name them in its tasks' `documentation` and write none of them
for a changed list, so a rollback past this revision deletes them.

Revision ID: b5d8f2a7c1e4
Revises: f4b8d2a6c1e9
"""

import json
import re
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b5d8f2a7c1e4"
down_revision: str | tuple[str, ...] | None = "f4b8d2a6c1e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_LISTED = "docs/listed/"
_NUMBER = 'CAST(substr("key", 5) AS INTEGER)'
_NUMBER_INDEX = "ix_documents_number"
_NUMBERED = re.compile(r"(doc-\d+)(?!\S)")
_BOARD_DOC = re.compile(r"(?:^|/)board/(?:archive/)?docs/(?:[^/]+/)?(doc-\d+)(?: - [^/]*|\.[^/]*)?$")
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://\S+")
_TASK_KEY = re.compile(r"([A-Za-z]+)-\d+(?:\.\d+)*")
_PATH = re.compile(
    r"[^\s]*/[^\s]*|(?:[^\s]*\.[A-Za-z0-9]{1,16}|\.[A-Za-z][A-Za-z0-9_\-]*"
    r"|(?:[Mm]akefile|GNUmakefile|Dockerfile|Containerfile|[Jj]ustfile|Jenkinsfile|Vagrantfile|Procfile|Gemfile"
    r"|Rakefile|CODEOWNERS|LICENSE|README|CHANGELOG)(?:\.[A-Za-z0-9_\-]+)*)(?::\d+(?:[-:]\d+)*)?"
)
_LISTS = (
    ("task_id", 'SELECT id, "references", documentation FROM tasks ORDER BY id'),
    ("milestone_id", "SELECT id, adrs, NULL FROM milestones ORDER BY id"),
)
_INSERT = sa.text(
    'INSERT INTO documents (id, "key", path, title, type, names, task_id, milestone_id, created_by, updated_by,'
    " target_path, target_url, target_document_id) VALUES (:id, :key, :path, :title, :type, :id, :task_id,"
    " :milestone_id, 'starpulse', 'starpulse', :target_path, :target_url, :target_document_id)"
)


def _normalized(path: str) -> str:
    while True:
        following = path.replace("/./", "/").replace("//", "/")
        following = following.removeprefix("./") or following
        trimmed = following.removesuffix("/.") if following.endswith("/.") else following.removesuffix("/")
        following = trimmed or following
        if following == path:
            return path
        path = following


def _doc_key(entry: str) -> str:
    """The id of the board doc `entry` names, empty for any other entry."""
    parts = [part for part in entry.split("/") if part not in ("", ".")]
    found = _NUMBERED.match(entry) or _BOARD_DOC.search("/".join(parts))
    return found.group(1) if found else ""


def _cited(entry: str, docs: dict[str, str], prefixes: set[str]) -> tuple[str, str, str] | None:
    """The target column, value and title of the reference `entry` is kept as, None for plain text."""
    if key := _doc_key(entry):
        return ("target_document_id", docs[key], key) if key in docs else None
    if _URL.fullmatch(entry):
        return "target_url", entry, entry
    if (task := _TASK_KEY.fullmatch(entry)) and task[1].lower() in prefixes:
        page = f"?view=kanban&task={entry.upper()}"
        return "target_url", page, page
    if _PATH.fullmatch(entry):
        path = _normalized(entry)
        return "target_path", path, path
    return None


def _entries(*lists: str | None) -> list[str]:
    held = [entry for text in lists if text for entry in json.loads(text) or () if isinstance(entry, str)]
    return [entry.strip() for entry in held if entry.strip()]


def _docs(db: sa.Connection) -> dict[str, str]:
    """The UUID of the doc each id and former id names: an id before a former one, an open doc before an archived one."""
    rows = db.execute(
        sa.text(
            "SELECT id, \"key\", coalesce(names, '') FROM documents WHERE type != 'reference'"
            " ORDER BY path LIKE 'archive/%', path"
        )
    ).all()
    named: dict[str, str] = {}
    for uuid_, key, _ in rows:
        named.setdefault(key, uuid_)
    for uuid_, _, names in rows:
        for name in names.split():
            named.setdefault(name, uuid_)
    return named


def upgrade() -> None:
    db = op.get_bind()
    docs = _docs(db)
    # `m` counts milestone keys, which name no task's page
    prefixes = set(db.execute(sa.text("SELECT prefix FROM task_counters WHERE prefix != 'm'")).scalars())
    # every doc's create reads the highest number, so it stays a seek however many rows the lists keep
    op.create_index(_NUMBER_INDEX, "documents", [sa.text(_NUMBER)])
    number = db.execute(sa.text(f"SELECT coalesce(max({_NUMBER}), 0) FROM documents")).scalar_one()
    cited_already: dict[str, set[tuple[str, str]]] = {}
    for parent, *targets in db.execute(
        sa.text(
            "SELECT coalesce(task_id, milestone_id), target_path, target_url, target_document_id FROM documents"
            " WHERE type = 'reference' AND path LIKE 'docs/%'"
        )
    ):
        held = zip(("target_path", "target_url", "target_document_id"), targets, strict=True)
        cited_already.setdefault(parent, set()).update(
            (column, _normalized(value) if column == "target_path" else value) for column, value in held if value
        )
    rows: list[dict[str, str | None]] = []

    def keep(column: str, parent: str, title: str, target: tuple[str, str] | None) -> None:
        nonlocal number
        number += 1
        row: dict[str, str | None] = dict.fromkeys(("task_id", "milestone_id", "target_path", "target_url"))
        row |= {"target_document_id": None, column: parent, "id": str(uuid.uuid7()), "key": f"doc-{number}"}
        row |= {"path": f"{_LISTED}doc-{number}.md", "title": title, "type": "reference" if target else "other"}
        if target:
            row[target[0]] = target[1]
        rows.append(row)

    for column, query in _LISTS:
        for parent, *lists in db.execute(sa.text(query)):
            targets_of: dict[tuple[str, str], str] = {}
            plain = False
            for entry in _entries(*lists):
                if cited := _cited(entry, docs, prefixes):
                    targets_of.setdefault(cited[:2], cited[2])
                else:
                    plain = True
            for target, title in targets_of.items():
                if target not in cited_already.get(parent, ()):
                    keep(column, parent, title, target)
            if plain:
                keep(column, parent, "References", None)
    if rows:
        db.execute(_INSERT, rows)


def downgrade() -> None:
    op.execute(sa.text(f"DELETE FROM documents WHERE path LIKE '{_LISTED}%'"))
    op.drop_index(_NUMBER_INDEX, table_name="documents")
