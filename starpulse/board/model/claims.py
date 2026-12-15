"""The session that holds a task: its frontmatter `assignee`, which the task actor alone writes."""

from collections.abc import Mapping
from typing import Any

from starpulse.board.model.writes import OPERATOR

__all__ = ["assignee_of", "freezer_session", "unfreeze_refusal"]


def assignee_of(frontmatter: Mapping[str, Any]) -> str:
    """The session that holds the task: its frontmatter `assignee`, else empty. A list is a profile, not a session."""
    value = frontmatter.get("assignee")
    return value.strip() if isinstance(value, str) else ""


def freezer_session(frozen: Mapping[str, Any]) -> str:
    """The session an agent's freeze names (`<harness>:<session>`), empty for the operator's."""
    by = str(frozen["by"])
    return "" if by == OPERATOR else by.partition(":")[2] or by


def unfreeze_refusal(task: str, frozen: Mapping[str, Any], who: str, *, started: bool, gone: bool) -> str:
    """Why `who` may not lift `task`'s freeze, else empty: the operator, the freezer and, for an agent's freeze, anyone
    once the task never started or the freezing session `gone` ended."""
    if who in (OPERATOR, frozen["by"]) or (frozen["by"] != OPERATOR and (not started or gone)):
        return ""
    return f"{task} is frozen by {frozen['by']}, and only they or the operator can lift it"
