"""The keep policy of each view as Admin's stored settings hold it."""

import time
from collections.abc import Callable

from starpulse.board.model.feed.keep import Keep
from starpulse.event_log.state.display_settings import DisplaySettings

__all__ = ["board_keeps"]


def board_keeps(settings: DisplaySettings, *, ttl: float = 2.0) -> Callable[[], tuple[Keep, ...]]:
    """The keeps of the Star Map and the Kanban as Admin set them, read from `settings` at most every `ttl` seconds; a
    value Admin would refuse is no choice made, so the views keep their defaults."""
    held: tuple[float, tuple[Keep, ...]] | None = None

    def read() -> tuple[Keep, ...]:
        nonlocal held
        if held is None or time.monotonic() - held[0] >= ttl:
            kept = settings.read()
            held = (
                time.monotonic(),
                (Keep(kept.starmap_keep, kept.starmap_hours), Keep(kept.kanban_keep, kept.kanban_hours)),
            )
        return held[1]

    return read
