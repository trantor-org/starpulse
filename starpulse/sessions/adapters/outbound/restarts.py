"""A restart over the harness's own seams: its process registry, and the `[bridge] resume` command."""

from collections.abc import Sequence
from dataclasses import dataclass

from starpulse.sessions.adapters.outbound.claude_code_notify import resume_with
from starpulse.sessions.identity import conversation
from starpulse.sessions.ports.harness import RunningSession, SessionHarness
from starpulse.sessions.ports.notify import Registration


@dataclass(frozen=True)
class HarnessRestarts:
    """Stops a session through `harness` and resumes it with `command`, its `{why}` reading `restart`."""

    harness: SessionHarness
    command: Sequence[str]

    def running(self, holder: str, continuation: str) -> RunningSession | None:
        return next(filter(None, map(self.harness.running_session, conversation(holder, continuation))), None)

    def stop(self, session: RunningSession) -> None:
        self.harness.stop(session)

    def resume(self, session: RunningSession, prompt: str) -> bool:
        resume = resume_with(self.command, why="restart")
        return resume(Registration(session.session, "", "", session.cwd), prompt)
