"""The helpers each session left running in the background, for a harness whose turn end names none: each is kept in the
`state` bucket from the call that launched it until its session ends. Whether one still runs is asked of its harness."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket

__all__ = ["Helpers", "cleared"]

_HELPERS = "sessions.helpers"


class _Harness(Protocol):
    def helper_over(self, session: str, helper: str, since: float, reach: Any) -> bool: ...


def cleared(state: Bucket, session: str) -> None:
    """Forget the helpers of `session`, whose process ended and took them with it. Raises `stream.Unavailable`."""
    kept.keep_entry(state, _HELPERS, session, None)


@dataclass(frozen=True, slots=True)
class Helpers:
    """The background helpers of every session, each judged by the one of `harnesses` that launched it, on the machine
    `reach` finds for a session that runs on another. Every method raises `stream.Unavailable`."""

    state: Bucket
    harnesses: Mapping[str, _Harness]
    reach: Callable[[str], Any] = lambda _session: None

    def launched(self, harness: str, session: str, helper: str, at: float) -> None:
        """Keep the `helper` that `session` of `harness` launched at `at`."""
        kept.swap_entry(self.state, _HELPERS, session, lambda held: {**(held or {}), helper: [harness, at]})

    def running(self, session: str) -> bool:
        """Whether a helper `session` launched still runs."""
        held = kept.load(self.state, kept.key(_HELPERS, session)) or {}
        return any(
            (adapter := self.harnesses.get(harness)) is not None
            and not adapter.helper_over(session, helper, at, self.reach)
            for helper, (harness, at) in held.items()
        )
