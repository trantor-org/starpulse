"""The task a pull request is linked to."""

from typing import Any

__all__ = ["PullLinks"]


class PullLinks:
    """The task a pull request is linked to: the unarchived task with a `delivers` or `cites` link to it, read from
    `model` (the read model, or a board feed over it)."""

    def __init__(self, model: Any) -> None:
        self._model = model

    def task_for(self, repository: str, number: int) -> str | None:
        cited = self._model.citing(f"change:github:{repository}:{number}")
        return cited[0] if cited else None
