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
# The recommended (first) option opens with a board command: an optional label such as `(a)` or `A:`, then the verb.
_BOARD_COMMAND = re.compile(
    r"^\s*(?:\(?[a-z1-9]\)|[a-z1-9][.:])?\s*(?:recommended:?\s*)?(?:park|parking|file|filing|close|closing|re-?run|re-?running)\b(?!-)",
    re.IGNORECASE,
)
# A blocker naming a transient board or HTTP error, a refused connection, a missing CLI or a guard failure.
_TRANSIENT = re.compile(
    r"\b(?:answered|returned|status|HTTP(?:\s+Error)?)\s+(?:404|5\d\d)\b|\b5\d\d\s+(?:Service|Bad|Gateway|Internal)"
    r"|connection\s+refused|failed\s+to\s+connect|command\s+not\s+found|\bguard\b[^.;]*\b(?:fail|exit|block|den(?:y|ie))",
    re.IGNORECASE,
)
_ACCEPT_OR_SILENCE = re.compile(r"^\W*(?:accept|silence|leave it firing|let it (?:fire|keep firing))\b", re.IGNORECASE)
_FIRING_ALERT = re.compile(r"^Firing alert\b")


def refusal(ask: OperatorAsk, task: Mapping[str, Any]) -> Refusal | None:
    """The first rule `ask` breaks for `task` (its `title`, `kind` and `mode`), else None."""
    unattended = task.get("mode") == "unattended"
    question = ask["question"]
    if _REVIEW_MOVE.search(question) and not re.search(r"\bor\b", question, re.IGNORECASE):
        return Refusal(
            "review_move",
            "question",
            "only the task actor moves a task to Review, once its pull request is ready with green checks: ready a "
            "green draft with `starpulse command run ready`, then leave the task In Progress for the actor; on pending "
            "checks end the turn (the verdict resumes the task), on failing ones run `starpulse:fix-checks`, and with "
            "no pull request yet run `starpulse:deliver`",
        )
    # A decide task's ask is its decision, so it always stands.
    if unattended and task.get("kind") != "decide" and _BOARD_COMMAND.search(ask["options"][0]):
        return Refusal(
            "unattended_board_command",
            "options.0",
            "an unattended task carries out a recommended board command instead of asking it (AGENTS.md Autonomy): "
            "park on a red check another task owns with `backlog-task park TASK-N --failure '<check step>: <error "
            "line>'`, which files the owner when none exists; on another task with `park TASK-N --until-task TASK-M`, "
            "filing it Ready first; close a task whose fix landed with `starpulse:deliver`; rerun or own a red check "
            "with `starpulse:fix-checks`. Ask only when the recommended option is a design or scope choice",
        )
    if unattended and _TRANSIENT.search(ask["blocker"]):
        return Refusal(
            "unattended_transient",
            "blocker",
            "an unattended task never asks the operator about a transient error (a board or HTTP 404 or 5xx, a refused "
            "connection, a missing CLI, a guard failing closed; AGENTS.md Autonomy): retry the call once it clears; if "
            "it persists, file the owner Ready `--type bug` with the error line and park the task --until-task TASK-M "
            "on it",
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
