"""The `profile` judge a task write's request model asks about each kind, type and description it is sent."""

from collections.abc import Callable, Mapping
from functools import cache
from typing import Any

from sqlalchemy import Engine

from starpulse.board.model.validation_profile import refusals
from starpulse.event_log.state.validation_profile import KeptProfile, kept_profile

Judging = Callable[[str | None, str, str], list[dict[str, Any]]]


def profile_judge(engine: Engine | None, read: Callable[[str], Mapping[str, Any] | None]) -> Judging:
    """The judge of one request: the applied profile is read once, on the first field checked, and the task an edit
    writes, by `read`, only when its new value is refused, so that resending the stored one is not."""
    applied = cache(lambda: KeptProfile() if engine is None else kept_profile(engine))

    def judge(task: str | None, field: str, value: str) -> list[dict[str, Any]]:
        profile = applied()
        found = refusals(profile.rules, profile.revision, {field: value})
        if found and task is not None:
            return refusals(profile.rules, profile.revision, {field: value}, read(task) or {})
        return found

    return judge
