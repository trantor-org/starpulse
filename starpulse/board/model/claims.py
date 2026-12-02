"""The session that holds a task: its frontmatter `assignee`, which the task actor alone writes."""

from collections.abc import Mapping
from typing import Any

from starpulse.board.model.seam import OPERATOR

__all__ = ["assignee_of", "unfreeze_refusal"]


def assignee_of(frontmatter: Mapping[str, Any]) -> str:
    """The session that holds the task: its frontmatter `assignee`, else empty. A list is a profile, not a session."""
    value = frontmatter.get("assignee")
    return value.strip() if isinstance(value, str) else ""


def unfreeze_refusal(task: str, frozen: Mapping[str, Any], who: str, *, started: bool) -> str:
    """Why `who` may not lift `task`'s freeze, else empty: the operator, the freezer and, for an agent's freeze of a
    never-started task, anyone."""
    if who in (OPERATOR, frozen["by"]) or (frozen["by"] != OPERATOR and not started):
        return ""
    return f"{task} is frozen by {frozen['by']}, and only they or the operator can lift it"
