"""The session that holds a task: its frontmatter `assignee`, which the task actor alone writes."""

from collections.abc import Mapping
from typing import Any

import _starpulse_board

from starpulse.board.model.writes import OPERATOR

__all__ = ["assignee_of", "freeze_refusal", "freezer_session", "unfreeze_refusal"]


def assignee_of(frontmatter: Mapping[str, Any]) -> str:
    """The session that holds the task: its frontmatter `assignee`, else empty. A list is a profile, not a session."""
    value = frontmatter.get("assignee")
    return value.strip() if isinstance(value, str) else ""


def freezer_session(frozen: Mapping[str, Any]) -> str:
    """The session an agent's freeze names (`<harness>:<session>`), empty for the operator's."""
    by = str(frozen["by"])
    return "" if by == OPERATOR else by.partition(":")[2] or by


def freeze_refusal(task: str, assignee: str, who: str) -> str:
    """Why `who` may not freeze `task`, else empty: a freeze halts the task's `assignee`, who could never lift its own."""
    return _starpulse_board.freeze_refusal(task, assignee, who) or ""


def unfreeze_refusal(task: str, frozen: Mapping[str, Any], who: str, *, started: bool, gone: bool) -> str:
    """Why `who` may not lift `task`'s freeze, else empty: the operator, the freezer and, for an agent's freeze, anyone
    once the task never started or the freezing session `gone` ended."""
    return _starpulse_board.unfreeze_refusal(task, str(frozen["by"]), who, started, gone) or ""
