"""Give Tasks a `stuck` mark and move the asks the task actor wrote itself into it.

No Event says who wrote an ask, so each is told apart by the wording the actor of the release before used, frozen here:
an ask that matches none of it stays a question. A moved ask stays in `ask` too, which the release before still reads;
a marked Task is read by its mark. The downgrade writes every mark's ask into `ask`.

Revision ID: a6e2d9c4f7b1
Revises: f7c2a9e4b1d8
"""

import json
import re
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "a6e2d9c4f7b1"
down_revision: str | tuple[str, ...] | None = "f7c2a9e4b1d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NO_PROGRESS = (
    "it settled idle again after its one nudge",
    "its session ended again after its one resume with no progress",
    "it ended its turn again with nothing declared and no progress",
)
_BY_HAND = ("start a session on it by hand", "rescope the task")
_UNSTARTED = {
    ("Start a session on it?", ("start it by hand", "rescope the task")),
    ("Start one by hand or rescope?", _BY_HAND),
}
#: The session a dispatch that never started names, whose replay a marked Task does not take.
_DISPATCH = re.compile(r"a dispatch of session (\S+) reported no start within ")
#: The question and options of each park on a fact, with how its blocker opens.
_FACT_PARKS = {
    ("Release it, re-park it on a new wait, or close it?", ("release it", "re-park it on a new wait", "close it")): (
        "it is still gated on "
    ),
    ("Redeliver or archive?", ("redeliver it on a new pull request", "archive the task")): "its delivery is gone",
    ("Which?", ("deliver the rest in a new session", "rescope the task")): "its pull request merged with work left",
}


def _marked(key: str, ask: dict[str, Any], started: str) -> list[str] | None:
    """What lifts the mark of an ask the actor wrote for `key`, None for an ask it did not write. `started` is the
    paragraph the actor kept of a failed start, which the holder at work lifts."""
    happened, blocker, question = ask["happened"], ask["blocker"], ask["question"]
    options = tuple(ask["options"])
    if (opens := _FACT_PARKS.get((question, options))) is not None:
        return [] if blocker.startswith(opens) else None
    if (question, options) == (
        "Fix it on the task branch and redeliver, or rescope?",
        ("fix it on the task branch and redeliver", "rescope the task"),
    ):
        return ["pull_request"] if blocker == "its required checks fail on the pull request head" else None
    if blocker == "its text names no blocker":
        return [] if happened.startswith("Task actor fault:") else None
    if not happened.startswith(f"{key} "):  # every failed start opens with its task
        return None
    silent = ["wait"] if blocker.startswith(_NO_PROGRESS) else []
    if options == ("resume it by hand", "rescope the task"):
        if question == "Which?":
            return ["pull_request", *silent]
        if question == "Which hook blocks, and how do you clear it?":
            return []
        return silent or None if question.startswith("Open: ") else None
    if (question, options) not in _UNSTARTED:
        return None
    lead = f"{happened.rstrip('. ')}. Blocker: {blocker.rstrip('. ')}."
    return ["work"] if started == f"{lead} Options: {'; '.join(options)}. {question}" else []


def _loaded(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def upgrade() -> None:
    op.add_column("tasks", sa.Column("stuck", sa.JSON(), nullable=True))
    bind = op.get_bind()
    for row in bind.execute(sa.text('SELECT id, "key", ask, actor_memory FROM tasks WHERE ask IS NOT NULL')).all():
        if not isinstance(ask := _loaded(row.ask), dict):
            continue
        memory = _loaded(row.actor_memory) or {}
        if (lifted_by := _marked(row.key, ask, memory.get("start_ask") or "")) is None:
            continue
        if found := _DISPATCH.search(ask["blocker"]):
            memory = memory | {"unstarted": found[1]}
        values = {"mark": json.dumps({"ask": ask, "lifted_by": lifted_by}), "memory": json.dumps(memory), "id": row.id}
        bind.execute(sa.text("UPDATE tasks SET stuck = :mark, actor_memory = :memory WHERE id = :id"), values)


def downgrade() -> None:
    bind = op.get_bind()
    for row in bind.execute(sa.text("SELECT id, stuck FROM tasks WHERE stuck IS NOT NULL")).all():
        if isinstance(mark := _loaded(row.stuck), dict):
            values = {"ask": json.dumps(mark["ask"]), "id": row.id}
            bind.execute(sa.text("UPDATE tasks SET ask = :ask WHERE id = :id"), values)
    with op.batch_alter_table("tasks") as tasks:
        tasks.drop_column("stuck")
