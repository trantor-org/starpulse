"""What a policy's session actions ask of the host a task's session runs on: send, start, pause, resume and stop.

A host that cannot do what is asked raises `SessionRefused` and does nothing else: the policy runner records the
refusal as a failed action, and the session is left as it was (a pause that cannot run never ends the session).
"""

from typing import Protocol


class SessionRefused(Exception):
    """The host cannot do what was asked, or the attempt failed; the message says why."""


class SessionHost(Protocol):
    def running(self, session: str) -> bool:
        """Whether `session`, a holder as the task names it, has a running process."""
        ...

    def message(self, session: str, text: str) -> None:
        """Post `text` to the live session's inbox."""
        ...

    def start(self, task: str, verb: str) -> str:
        """Start `task`'s session, opening on `verb` (`Start`, `Verify`); the session it started."""
        ...

    def pause(self, task: str) -> None:
        """Freeze `task`'s session without ending it."""
        ...

    def resume(self, task: str) -> None:
        """Thaw `task`'s paused session."""
        ...

    def stop(self, task: str) -> None:
        """End `task`'s session."""
        ...
