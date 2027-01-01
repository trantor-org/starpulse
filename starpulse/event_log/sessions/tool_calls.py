"""The finished tool calls of each session, counted in the `state` bucket for a harness that slows while a turn writes no
text: Cursor redraws every call made since the turn's last one, so it is asked for a line every `LINE_EVERY` calls."""

from dataclasses import dataclass

from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket

__all__ = ["LINE_EVERY", "ToolCalls"]

#: The finished tool calls between two requests for a line. A turn that wrote no text took over 90 s a step past some
#: 115 calls; one asked at this spacing stayed under 10 s through 150, though it passed some requests over.
LINE_EVERY = 25
_CALLS = "sessions.tool_calls"


@dataclass(frozen=True, slots=True)
class ToolCalls:
    """The count of every session. Every method raises `stream.Unavailable`."""

    state: Bucket

    def line_due(self, session: str, read: bool) -> bool:
        """Count a finished tool call of `session`; whether the answer to it asks for a line of text. A line due at a
        call whose answer the harness does not `read` is asked at the next it reads, moving no later request."""
        due = False

        def counted(held: int | None) -> int:
            nonlocal due
            count = (held or 0) + 1
            due = read and count >= LINE_EVERY
            return count % LINE_EVERY if due else count

        kept.swap_entry(self.state, _CALLS, session, counted)
        return due

    def cleared(self, session: str) -> None:
        """Forget the count of `session`, which quit."""
        kept.keep_entry(self.state, _CALLS, session, None)
