"""The handover of a restart: the checkpoint comment a held task gets before its session is stopped, and the prompt the
resumed session takes."""

import uuid
from collections.abc import Mapping
from typing import Any

from starpulse.contracts.tasks.operator_ask import AUTOMATED_NOTICE, RESTART_CHECKPOINT


def refusal_of(memory: Mapping[str, Any]) -> str:
    """Why a rule refused the task's move, from the memory the task actor keeps on it; empty when none stands. A hold or
    flag is saved under the same `refused`, marked `hold`, and is no refusal."""
    return "" if memory.get("hold") else str(memory.get("refused") or "")


def checkpoint_comment(state: str, record: Mapping[str, Any]) -> tuple[str, str]:
    """A new checkpoint's id and the comment it opens, from the task's lane and record."""
    checkpoint = f"ckpt-{uuid.uuid4().hex[:8]}"
    criteria = record.get("acceptanceCriteria") or []
    done = [f"#{c['n']} {c['text']}" for c in criteria if c.get("checked")]
    left = [f"#{c['n']} {c['text']}" for c in criteria if not c.get("checked")]
    refusal = refusal_of(record.get("actorMemory") or {})  # what the resumed session has yet to act on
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
