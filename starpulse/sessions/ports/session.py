"""What a policy's session actions ask of the host a task's session runs on: send, pause, resume and stop; a start is the task actor's.

A host that cannot do what is asked raises `SessionRefused` and does nothing else: the task actor records the
refusal as a failed action, and the session is left as it was (a pause that cannot run never ends the session).
"""

from typing import Protocol


class SessionRefused(Exception):
    """The host cannot do what was asked, or the attempt failed; the message says why."""


class SessionHost(Protocol):
    def running(self, session: str) -> bool:
        """Whether `session`, a holder as the task names it, has a running process."""
        ...

    def can_watch(self, session: str) -> bool:
        """Whether `session`'s harness can watch it, without which it is never replaced."""
        ...

    def user_wrote_at(self, session: str, since: float) -> float | None:
        """When the user last typed a message in `session`, None when not after `since` or the host cannot tell."""
        ...

    def message(self, session: str, text: str) -> None:
        """Post `text` to the live session's inbox."""
        ...

    def pause(self, task: str, holder: str) -> None:
        """Freeze the session `holder` names, held for `task`, without ending it or waiting for it to settle."""
        ...

    def resume(self, task: str) -> None:
        """Thaw what `pause` froze for `task`."""
        ...

    def stop(self, session: str) -> None:
        """End `session`'s process; one with none running has nothing to end."""
        ...
