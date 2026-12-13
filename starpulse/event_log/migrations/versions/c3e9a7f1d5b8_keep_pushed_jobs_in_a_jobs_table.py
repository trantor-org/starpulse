"""Keep the jobs no runs adapter can be asked about in a `jobs` table, one row per job.

The pushed workflows were one JSON snapshot in `checkpoints` under `runs:events`; each is copied here, keyed by the
instance that pushed it (empty for a bare push) and its name. Additive: the snapshot row stays for the release before
this one, which still reads it.

Revision ID: c3e9a7f1d5b8
Revises: a3f9c6d1e8b4
"""

import json
import uuid

import sqlalchemy as sa
from alembic import op

revision: str = "c3e9a7f1d5b8"
down_revision: str | tuple[str, ...] | None = "a3f9c6d1e8b4"
branch_labels = None
depends_on = None

_SNAPSHOT = "runs:events"
#: The run statuses as this revision wrote them, frozen so a later change to the set does not rewrite it.
_STATUSES = ("not_started", "queued", "running", "succeeded", "failed", "aborted", "skipped")


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("jobs"):
        op.create_table(
            "jobs",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("instance", sa.String(), nullable=False),
            sa.Column("name", sa.String(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("run_id", sa.String(), nullable=False),
            sa.Column("started_at", sa.String(), nullable=False),
            sa.Column("finished_at", sa.String(), nullable=False),
            sa.Column("steps", sa.JSON(), nullable=False),
            sa.UniqueConstraint("instance", "name"),
            sa.CheckConstraint(f"status IN ({', '.join(map(repr, _STATUSES))})", name="ck_jobs_status"),
        )
    if not sa.inspect(bind).has_table("checkpoints"):
        return
    state = bind.execute(sa.text("SELECT state FROM checkpoints WHERE name = :n"), {"n": _SNAPSHOT}).scalar()
    dags = (json.loads(state) if isinstance(state, str) else state or {}).get("dags") or {}
    for key, dag in dags.items():
        instance, slash, name = key.partition("/")
        bind.execute(
            sa.text(
                "INSERT OR IGNORE INTO jobs (id, instance, name, status, run_id, started_at, finished_at, steps)"
                " VALUES (:id, :instance, :name, :status, :run_id, :started_at, :finished_at, :steps)"
            ),
            {
                "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"jobs:{key}")),
                "instance": instance if slash else "",
                "name": name if slash else key,
                "status": dag.get("status") if dag.get("status") in _STATUSES else "not_started",
                "run_id": dag.get("runId") or "",
                "started_at": dag.get("startedAt") or "",
                "finished_at": dag.get("finishedAt") or "",
                "steps": json.dumps(dag.get("steps") or []),
            },
        )


def downgrade() -> None:
    """The table is additive, so a downgrade keeps it."""
