"""A restart over the harness's own seams: its process registry, and the `[bridge] resume` command."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from sqlalchemy import Engine

from starpulse.event_log import session_tasks
from starpulse.sessions.adapters.outbound.claude_code_notify import resume_with
from starpulse.sessions.identity import conversation
from starpulse.sessions.ports.harness import Account, RunningSession, SessionHarness
from starpulse.sessions.ports.notify import Registration


def account_env(engine: Engine, harness: str, accounts: Sequence[Account]) -> Callable[[str], Mapping[str, str]]:
    """The environment a resume of a session of `harness` takes: that of the account its row records, else none."""
    envs = {account.name: account.env for account in accounts if account.harness == harness}
    if not envs:
        return lambda session: {}
    return lambda session: envs.get(session_tasks.account_of(engine, harness, session), {})


@dataclass(frozen=True)
class HarnessRestarts:
    """Stops a session through `harness` and resumes it with `command`, its `{why}` reading `restart`."""

    harness: SessionHarness
    command: Sequence[str]
    prompts: bool = True
    """Whether the session-start service can resume a session on a prompt of its user's; the built-in starter cannot."""
    env_of: Callable[[str], Mapping[str, str]] = field(kw_only=True)

    def running(self, holder: str, continuation: str) -> RunningSession | None:
        return next(filter(None, map(self.harness.running_session, conversation(holder, continuation))), None)

    def stopped(self, holder: str, continuation: str) -> str:
        running = self.running(holder, continuation)
        session = running.session if running else self.harness.local_id(continuation or holder)
        return session if self.prompts and session and self.harness.user_stopped(session) else ""

    def stop(self, session: RunningSession) -> None:
        self.harness.stop(session)

    def resume(self, session: RunningSession, prompt: str) -> bool:
        resume = resume_with(self.command, why="restart", env_of=self.env_of)
        return resume(Registration(session.session, "", "", session.cwd), prompt)
