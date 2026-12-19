"""Move the GitHub adapter's pull request values to `github_pulls`, leaving the pull store each one's verdict record.

Every dropped column moves to a row of `github_pulls` under its pull request, the events' `verdict` with them, and
`pull_requests.verdict` becomes what a reader judged of the row before: the events' verdict with the state, draft flag,
branches and merge the columns held, else the one those columns amount to. The release before this one reads the dropped
columns, so the drop is marked: a rollback runs `downgrade`, which moves every value back.

Revision ID: e3a7c1f9b5d8
Revises: d9f3b7a1c5e2
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "e3a7c1f9b5d8"
down_revision: str | tuple[str, ...] | None = "d9f3b7a1c5e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: Each moved column: its name, its name in the adapter's values, its type and whether it is required.
_MOVED = (
    ("is_draft", "isDraft", sa.Boolean(), True),
    ("mergeable", "mergeable", sa.String(), True),
    ("base", "baseRefName", sa.String(), True),
    ("head", "headRefOid", sa.String(), True),
    ("body", "body", sa.Text(), True),
    ("checks", "checks", sa.String(), True),
    ("required", "requiredChecks", sa.JSON(), True),
    ("threads", "threads", sa.Integer(), True),
    ("merged_at", "mergedAt", sa.String(), False),
    ("merge_sha", "mergeSha", sa.String(), False),
    ("fetched_at", "fetchedAt", sa.DateTime(timezone=True), True),
    ("head_ref", "headRefName", sa.String(), False),
    ("unresolved", "unresolvedThreads", sa.JSON(), False),
    ("title", "title", sa.String(), False),
    ("rollup", "rollup", sa.JSON(), False),
)
_CHECKED = {
    "mergeable": "mergeable IN ('MERGEABLE', 'CONFLICTING', 'UNKNOWN')",
    "checks": "checks IN ('pass', 'pending', 'failing', 'none')",
}


def _pulls() -> sa.TableClause:
    return sa.table(
        "pull_requests",
        sa.column("id", sa.String()),
        sa.column("state", sa.String()),
        sa.column("verdict", sa.JSON()),
        sa.column("detail", sa.JSON()),
        *(sa.column(name, kind) for name, _, kind, _ in _MOVED),
    )


def _values_table() -> sa.TableClause:
    return sa.table(
        "github_pulls",
        sa.column("pull_request_id", sa.String()),
        sa.column("fields", sa.JSON()),
        sa.column("detail", sa.JSON()),
    )


def _checks(state: str, values: dict[str, Any]) -> str:
    """The checks status a reader judged of the columns, as `checks_verdict` gave it."""
    head, posted = values["headRefOid"], values["rollup"]
    if state != "OPEN":
        return values["checks"]
    if not head:
        return "pending"
    if posted is None:
        return "failing" if any(check["result"] == "failing" for check in values["requiredChecks"]) else "pending"
    if posted.get("sha") != head:
        return "pending"
    return {"passed": "pass", "failing": "failing"}.get(str(posted.get("state")), "pending")


def _verdict(state: str, values: dict[str, Any]) -> Any:
    """The verdict record a reader judged of the row, as `verdict_of` gave it."""
    judged = values["verdict"]
    if not isinstance(values["requiredChecks"], list):  # no release wrote such a row: it keeps what it holds
        return judged
    if not judged:
        checks = {"pass": "passed", "failing": "failed"}.get(_checks(state, values), "pending")
        pending = any(check["result"] == "pending" for check in values["requiredChecks"])
        return {
            "state": state.lower(),
            "draft": values["isDraft"],
            "head": values["headRefOid"],
            "branch": values["headRefName"] or "",
            "base": values["baseRefName"],
            "checks": checks,
            "settled": checks == "passed" or checks == "failed" and not pending,
            "conflict": {"MERGEABLE": "mergeable", "CONFLICTING": "conflicted"}.get(values["mergeable"], "unknown"),
            "unresolved": values["threads"],
            "merge_commit": values["mergeSha"] or "",
            "merged_at": values["mergedAt"],
        }
    branches = {"base": values["baseRefName"], "branch": judged["branch"] or values["headRefName"] or ""}
    if judged["state"] == "merged":
        return judged | branches
    ended = {"merged_at": values["mergedAt"], "merge_commit": values["mergeSha"] or ""}
    return judged | {"state": state.lower(), "draft": values["isDraft"]} | ended | branches


def upgrade() -> None:
    op.create_table(
        "github_pulls",
        sa.Column("pull_request_id", sa.String(), nullable=False),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(["pull_request_id"], ["pull_requests.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("pull_request_id"),
    )
    db, pulls = op.get_bind(), _pulls()
    moved, published = [], []
    for row in db.execute(sa.select(pulls)).mappings():
        values = {name: row[column] for column, name, _, _ in _MOVED} | {"verdict": row["verdict"]}
        if (at := values["fetchedAt"]) is not None:
            values["fetchedAt"] = (at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp()
        moved.append({"pull_request_id": row["id"], "fields": values, "detail": row["detail"]})
        published.append({"pull": row["id"], "verdict": _verdict(row["state"], values)})
    if moved:
        db.execute(sa.insert(_values_table()), moved)
        db.execute(sa.update(pulls).where(pulls.c.id == sa.bindparam("pull")), published)
    with op.batch_alter_table("pull_requests") as batch:
        for name in _CHECKED:
            batch.drop_constraint(f"ck_pull_requests_{name}", type_="check")
        for column, *_ in _MOVED:
            batch.drop_column(column)
        batch.drop_column("detail")


def downgrade() -> None:
    for column, _, kind, _ in _MOVED:
        op.add_column("pull_requests", sa.Column(column, kind, nullable=True))
    op.add_column("pull_requests", sa.Column("detail", sa.JSON(), nullable=True))
    db, pulls, values_table = op.get_bind(), _pulls(), _values_table()
    restored = []
    for row in db.execute(sa.select(values_table)).mappings():
        values = dict(row["fields"])
        if (at := values["fetchedAt"]) is not None:
            values["fetchedAt"] = datetime.fromtimestamp(at, UTC).replace(tzinfo=None)
        restored.append(
            {column: values[name] for column, name, _, _ in _MOVED}
            | {"pull": row["pull_request_id"], "verdict": values["verdict"], "detail": row["detail"]}
        )
    if restored:
        db.execute(sa.update(pulls).where(pulls.c.id == sa.bindparam("pull")), restored)
    with op.batch_alter_table("pull_requests") as batch:
        for column, _, kind, required in _MOVED:
            if required:
                batch.alter_column(column, existing_type=kind, nullable=False)
        for name, rule in _CHECKED.items():
            batch.create_check_constraint(f"ck_pull_requests_{name}", rule)
    op.drop_table("github_pulls")
