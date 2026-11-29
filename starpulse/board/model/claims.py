"""The session that holds a task: its frontmatter `assignee`, which the task actor alone writes."""

from collections.abc import Mapping
from typing import Any

from starpulse.board.model.seam import OPERATOR

__all__ = ["assignee_of", "unfreeze_refusal"]


def assignee_of(frontmatter: Mapping[str, Any]) -> str:
    """The session that holds the task: its frontmatter `assignee`, else empty. A list is a profile, not a session."""
    value = frontmatter.get("assignee")
    return value.strip() if isinstance(value, str) else ""


def unfreeze_refusal(task: str, frozen: Mapping[str, Any], who: str) -> str:
    """Why `who` may not lift `task`'s freeze `frozen`, else empty: only the operator and the freezer it names may."""
    if who in (OPERATOR, frozen["by"]):
        return ""
    return f"{task} is frozen by {frozen['by']}, and only they or the operator can lift it"
