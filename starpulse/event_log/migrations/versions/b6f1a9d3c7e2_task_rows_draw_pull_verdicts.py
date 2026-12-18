"""Each Task row draws its pull requests as their verdicts.

`tasks.prs` holds the card the API serves, so its stored JSON is rewritten: an archived Task whose pull request ended is
never restated from the pull store again. A downgrade writes the old names back, with the merge commit and time the
pull store holds.

Revision ID: b6f1a9d3c7e2
Revises: 541306a68ee3
"""

from collections.abc import Callable, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "b6f1a9d3c7e2"
down_revision: str | tuple[str, ...] | None = "541306a68ee3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_TASKS = sa.table("tasks", sa.column("id", sa.String), sa.column("prs", sa.JSON))
_PULLS = sa.table(
    "pull_requests",
    sa.column("repo", sa.String),
    sa.column("number", sa.Integer),
    sa.column("merged_at", sa.String),
    sa.column("merge_sha", sa.String),
    sa.column("verdict", sa.JSON),
)
_CHECKS = {"pass": "passed", "failing": "failed"}
_CONFLICTS = {"MERGEABLE": "mergeable", "CONFLICTING": "conflicted"}
_KEPT = ("repo", "number", "state", "isDraft", "threads")


def _verdicts(pull: dict[str, Any]) -> dict[str, Any]:
    return {name: pull[name] for name in _KEPT} | {
        "checksVerdict": _CHECKS.get(pull["checks"], "pending"),
        "checksSettled": True,
        "conflictVerdict": _CONFLICTS.get(pull["mergeable"], "unknown"),
        "url": f"https://github.com/{pull['repo']}/pull/{pull['number']}",
    }


def _merge(pull: dict[str, Any]) -> dict[str, Any]:
    """The merge time and commit the pull store holds of `pull`, which its verdict card leaves out."""
    held = sa.select(
        sa.func.coalesce(sa.func.json_extract(_PULLS.c.verdict, "$.merged_at"), _PULLS.c.merged_at),
        sa.func.coalesce(
            sa.func.nullif(sa.func.json_extract(_PULLS.c.verdict, "$.merge_commit"), ""), _PULLS.c.merge_sha
        ),
    ).where(_PULLS.c.repo == pull["repo"], _PULLS.c.number == pull["number"])
    merged_at, commit = op.get_bind().execute(held).first() or (None, None)
    return {"mergedAt": merged_at, "mergeSha": commit}


def _forge_fields(pull: dict[str, Any]) -> dict[str, Any]:
    checks = {now: was for was, now in _CHECKS.items()}
    conflicts = {now: was for was, now in _CONFLICTS.items()}
    return (
        {name: pull[name] for name in _KEPT}
        | {
            "checks": checks.get(pull["checksVerdict"], "pending"),
            "mergeable": conflicts.get(pull["conflictVerdict"], "UNKNOWN"),
        }
        | _merge(pull)
    )


def _rewrite(card: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    db = op.get_bind()
    held = db.execute(sa.select(_TASKS).where(sa.cast(_TASKS.c.prs, sa.Text) != "[]")).all()
    for row in held:
        if not isinstance(row.prs, list):  # not a list of cards, so not this revision's to rewrite
            continue
        db.execute(sa.update(_TASKS).where(_TASKS.c.id == row.id).values(prs=[card(pull) for pull in row.prs]))


def upgrade() -> None:
    _rewrite(_verdicts)


def downgrade() -> None:
    _rewrite(_forge_fields)
