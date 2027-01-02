"""The notify capability of a harness adapter: tell a running or ended session about events on its subscribed subjects.

A `Registration` is what the harness gave the session to be reached by: its inbox socket and token, and the directory
it works in. An adapter's `notify` hands it the events of one delivery, oldest first, and says whether they reached the
session; an event that did not is delivered again.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

#: The registry folder of the registrations, beside the config unless `[bridge] sessions_dir` names another.
DIRECTORY = "starpulse-sessions"


@dataclass(frozen=True)
class Line:
    """One event as one line of text, on the subject it was published to, a `session-line`'s with a digest of its text;
    `payload` is the text without the event id. `asked` is whether only the session's own `board_subscribe` brought it, no claim of its. `lane` is the lane
    delivery judged a holder's wake by, empty for a line counted by the lane its task is in then."""

    subject: str
    text: str
    payload: str = field(default="", compare=False)
    asked: bool = field(default=False, compare=False)
    lane: str = field(default="", compare=False)


@dataclass(frozen=True)
class Registration:
    session: str
    socket: str
    token: str
    cwd: str
    #: Whether the post that made it came from the hook that ends a turn, with no job of the turn's left running.
    turn_ended: bool = False
    #: How the harness says the session was opened, `sdk-cli` for a Remote Control one; empty when its hook does not say.
    entrypoint: str = ""
    #: The harness's settings folder the session runs under, empty for the harness's default; None when it did not say.
    config_dir: str | None = None


#: What takes the lines of an ended session in place of a resume: True when taken, False to deliver them again, None
#: when nothing takes them, so the notifier resumes the session.
Ended = Callable[[Sequence[Line]], "bool | None"]


class Notifier(Protocol):
    def notify(self, registration: Registration, lines: Sequence[Line], ended: Ended | None = None) -> bool: ...
