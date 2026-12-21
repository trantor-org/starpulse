"""The rules a park's ask meets beyond its shape, judged on the task that asks: each names the field it refuses."""

import re
from collections.abc import Mapping
from typing import Any, NamedTuple

from starpulse.contracts.operator_ask import OperatorAsk

__all__ = ["Refusal", "refusal"]


class Refusal(NamedTuple):
    """An ask the board refuses: the `rule` that did, the `field` it names (`question`, `options.0`) and the reason."""

    rule: str
    field: str
    message: str


_REVIEW_MOVE = re.compile(r"\b(?:move|moving|send|put)\b[^?]*\bto\s+(?:the\s+)?review\b[^?]*\?\s*$", re.IGNORECASE)
_ACCEPT_OR_SILENCE = re.compile(r"^\W*(?:accept|silence|leave it firing|let it (?:fire|keep firing))\b", re.IGNORECASE)
_FIRING_ALERT = re.compile(r"^Firing alert\b")


def refusal(ask: OperatorAsk, task: Mapping[str, Any]) -> Refusal | None:
    """The first rule `ask` breaks for `task` (its `title`), else None."""
    question = ask["question"]
    if _REVIEW_MOVE.search(question) and not re.search(r"\bor\b", question, re.IGNORECASE):
        return Refusal(
            "review_move",
            "question",
            "only the task actor moves a task to Review, once its pull request is ready with green checks: ready a "
            "green draft with `command_run` of `ready`, then leave the task In Progress for the actor; on pending "
            "checks end the turn (the verdict resumes the task), on failing ones run `starpulse:fix-checks`, and with "
            "no pull request yet run `starpulse:deliver`",
        )
    if _FIRING_ALERT.search(str(task.get("title") or "")) and all(_ACCEPT_OR_SILENCE.search(o) for o in ask["options"]):
        return Refusal(
            "firing_alert_accept_or_silence",
            "options",
            "a firing-alert task asks the operator only to accept the alert firing or to silence it: ship the fix "
            "through `starpulse:deliver`, or file its fix tasks and end the task; park `--operator` only for a step "
            "the operator alone takes, such as a credential or hardware fault",
        )
    return None
