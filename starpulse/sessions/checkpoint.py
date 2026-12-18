"""The handover of a restart: the checkpoint comment a held task gets before its session is stopped, and the prompt the
resumed session takes."""

import uuid
from collections.abc import Mapping
from typing import Any

from starpulse.contracts.operator_ask import AUTOMATED_NOTICE, RESTART_CHECKPOINT

_REVIEW_REFUSED = "Review refused:"


def checkpoint_comment(state: str, record: Mapping[str, Any]) -> tuple[str, str]:
    """A new checkpoint's id and the comment it opens, from the task's lane and record."""
    checkpoint = f"ckpt-{uuid.uuid4().hex[:8]}"
    criteria = list(enumerate(record.get("acceptanceCriteria") or [], 1))
    done = [f"#{n} {c['text']}" for n, c in criteria if c.get("checked")]
    left = [f"#{n} {c['text']}" for n, c in criteria if not c.get("checked")]
    comments = [comment["text"] for comment in record.get("comments") or []]
    # A refusal that is still the latest comment is the word the resumed session has yet to act on.
    refusal = comments[-1] if comments and comments[-1].startswith(_REVIEW_REFUSED) else ""
    steps = ["rework per the refusal above", *left] if refusal else left or ["all criteria checked"]
    pulls = "; ".join(f"#{pull['number']} {pull['state']}" for pull in record.get("pulls") or [])
    text = "\n".join(
        [
            f"{RESTART_CHECKPOINT}{checkpoint}",
            f"state: {state}",
            f"pull requests: {pulls or 'none'}",
            "done: " + ("; ".join(done) or "no criterion checked yet"),
            *([f"unanswered: {refusal}"] if refusal else []),
            "next: " + "; ".join(steps),
            "The session is stopped and resumed under the same session id; this comment is its handover.",
        ]
    )
    return checkpoint, text


def resume_prompt(task: str, checkpoint: str) -> str:
    return (
        f"{AUTOMATED_NOTICE} Restarted. Read the task comment `{checkpoint}` on {task} "
        f"(`board_task` of {task}), then continue from its next line."
    )
