"""One name per harness and one id per session: the enum names and the session UUID, stored; a session's profile.

`claude` becomes `claude-code` in `session_tasks`, `signal_folds`, the scheduler's settings and the `session:` refs of
`task_links`. A session ref names the session by its UUID: a bridge id or claude.ai URL is mapped to the UUID of the local
transcript that declares it. A `holds` link whose session has no such transcript names nothing that can be reopened and is
dropped, unless its task is open: then the revision stops, naming the tasks, and drops nothing. `requested_by` keeps the
text of a session no transcript names, with the harness name renamed. `session_tasks.profile` is the profile a session's
start carried; a binding written before it was kept holds none.

Revision ID: b8d2f4a6c1e3
Revises: e2b6d9a41c75
"""

import json
import logging
import re
import uuid
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "b8d2f4a6c1e3"
down_revision: str | tuple[str, ...] | None = "e2b6d9a41c75"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger(__name__)

_LEGACY = {"claude": "claude-code"}
_HARNESSES = ("claude-code", "cursor")
_SESSION_REF = re.compile(r"session:([a-z][a-z0-9-]*):(.+)", re.DOTALL)
_BRIDGE = re.compile(r"(?:https?://\S+/)?(?:session|cse)_(\w+)/?")
_BRIDGE_FIELD = re.compile(rb'"bridgeSessionId"\s*:\s*"(?:session|cse)_(\w+)"')
_CHUNK = 4 * 1024 * 1024
_CLOSED = ("Done", "Archived")


def _uuid_of(text: str) -> str | None:
    try:
        return str(uuid.UUID(text))
    except ValueError:
        return None


def _bridge_key(text: str) -> str:
    found = _BRIDGE.fullmatch(text)
    return found[1] if found else text.removeprefix("session_")


def _transcript_uuids(bridges: set[str]) -> dict[str, str]:
    """The UUID of the local transcript declaring each of `bridges` (a bridge id's text after `session_`), where one does."""
    found: dict[str, str] = {}
    if not bridges:
        return found
    for path in sorted((Path("~/.claude/projects").expanduser()).glob("*/*.jsonl")):
        if _uuid_of(path.stem) is None:
            continue
        try:
            with path.open("rb") as handle:
                tail = b""
                while chunk := handle.read(_CHUNK):
                    for match in _BRIDGE_FIELD.finditer(tail + chunk):
                        if (bridge := match[1].decode()) in bridges:
                            found.setdefault(bridge, str(uuid.UUID(path.stem)))
                    tail = chunk[-256:]
        except OSError:
            continue
    return found


class Resolver:
    def __init__(self, uuids: dict[str, str]) -> None:
        self.uuids = uuids

    def session(self, text: str) -> str | None:
        """The UUID `text` names, or None when it is no UUID and no local transcript declares it."""
        return _uuid_of(text) or self.uuids.get(_bridge_key(text))

    def ref(self, text: str, *, keep: bool) -> str | None:
        """`text`, a `session:<harness>:<id>` ref, with the enum name and the session's UUID; None when its session has
        no UUID. With `keep` a session with none keeps its id and only the harness is renamed."""
        found = _SESSION_REF.fullmatch(text)
        if found is None:
            return text
        harness = _LEGACY.get(found[1], found[1])
        if harness not in _HARNESSES:
            return text
        session = self.session(found[2])
        if session is None and not keep:
            return None
        return f"session:{harness}:{session or found[2]}"


def _session_names(db: sa.Connection) -> set[str]:
    """Every session id the stored rows name that is no UUID."""
    names = {row[0] for row in db.execute(sa.text("SELECT session FROM session_tasks"))}
    for column in ("ref", "requested_by"):
        for (text,) in db.execute(sa.text(f"SELECT {column} FROM task_links WHERE {column} LIKE 'session:%'")):  # noqa: S608
            if found := _SESSION_REF.fullmatch(text):
                names.add(found[2])
    return {name for name in names if _uuid_of(name) is None}


def _rename_harness(db: sa.Connection, table: str) -> None:
    """Rename the harness of `table`'s rows; a row the new name already holds stops the migration, deleting none."""
    for old, new in _LEGACY.items():
        db.execute(sa.text(f"UPDATE {table} SET harness = :new WHERE harness = :old"), {"old": old, "new": new})  # noqa: S608


def _session_tasks(db: sa.Connection, resolver: Resolver) -> None:
    """Key each binding by its session's UUID; one whose session has none names no transcript and stops the migration."""
    _rename_harness(db, "session_tasks")
    for harness, session in db.execute(sa.text("SELECT harness, session FROM session_tasks")).all():
        if (named := resolver.session(session)) == session:
            continue
        if named is None:
            raise RuntimeError(
                f"no session UUID names the {harness} session {session} that session_tasks binds to a task"
            )
        db.execute(
            sa.text("UPDATE session_tasks SET session = :named WHERE harness = :harness AND session = :session"),
            {"harness": harness, "session": session, "named": named},
        )


def _settings(db: sa.Connection) -> None:
    for key, value in db.execute(sa.text("SELECT key, value FROM settings WHERE key LIKE 'scheduler.%'")).all():
        stored = json.loads(value) if isinstance(value, str) else value
        if isinstance(stored, str):
            renamed: object = _LEGACY.get(stored, stored)
        elif isinstance(stored, dict):
            renamed = {_LEGACY.get(name, name): cap for name, cap in stored.items()}
        else:
            continue
        if renamed != stored:
            db.execute(
                sa.text("UPDATE settings SET value = :value WHERE key = :key"),
                {"key": key, "value": json.dumps(renamed)},
            )


def _task_links(db: sa.Connection, resolver: Resolver) -> None:
    closed = {
        row[0]
        for row in db.execute(
            sa.text("SELECT id FROM tasks WHERE state IN :closed OR archived").bindparams(
                sa.bindparam("closed", expanding=True)
            ),
            {"closed": _CLOSED},
        )
    }
    rows = db.execute(
        sa.text(
            "SELECT id, task_id, role, ref, requested_by FROM task_links WHERE ref LIKE 'session:%' OR requested_by LIKE 'session:%'"
        )
    ).all()
    open_unrecoverable = sorted(
        {
            row.task_id
            for row in rows
            if row.ref.startswith("session:")
            and resolver.ref(row.ref, keep=False) is None
            and row.task_id not in closed
        }
    )
    if open_unrecoverable:
        raise RuntimeError(
            "no session UUID names the holder of these open tasks, so no `holds` link is dropped: "
            + ", ".join(open_unrecoverable)
        )
    for row in rows:
        ref = resolver.ref(row.ref, keep=False) if row.ref.startswith("session:") else row.ref
        if ref is None:
            db.execute(sa.text("DELETE FROM task_links WHERE id = :id"), {"id": row.id})
            continue
        requested_by = (
            resolver.ref(row.requested_by, keep=True) if row.requested_by.startswith("session:") else row.requested_by
        )
        if (ref, requested_by) != (row.ref, row.requested_by):
            db.execute(
                sa.text("UPDATE OR IGNORE task_links SET ref = :ref, requested_by = :by WHERE id = :id"),
                {"ref": ref, "by": requested_by, "id": row.id},
            )


def upgrade() -> None:
    db = op.get_bind()
    if "profile" not in {column["name"] for column in sa.inspect(db).get_columns("session_tasks")}:
        op.add_column("session_tasks", sa.Column("profile", sa.String(), nullable=True))
    resolver = Resolver(_transcript_uuids({_bridge_key(name) for name in _session_names(db)}))
    _task_links(db, resolver)
    _session_tasks(db, resolver)
    _rename_harness(db, "signal_folds")
    _settings(db)


def downgrade() -> None:
    with op.batch_alter_table("session_tasks") as batch:
        batch.drop_column("profile")
