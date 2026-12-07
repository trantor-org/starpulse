"""The session host over a harness adapter: its inbox notifier, its starter and the `[bridge]` commands."""

from collections.abc import Callable

from starpulse.contracts.adapters import StartFailedError
from starpulse.event_log.incident_scope import token
from starpulse.sessions.adapters.outbound.registry import Registry
from starpulse.sessions.ports.harness import SessionHarness
from starpulse.sessions.ports.notify import Line, Notifier
from starpulse.sessions.ports.session import SessionRefused

#: A command that takes the task and the lane it entered and says whether it exited 0: `SessionHarness.end_with`.
Command = Callable[[str, str], bool] | None
_SUBJECT = "starpulse.policy.message"


class HarnessHost:
    def __init__(
        self,
        harness: SessionHarness,
        registry: Registry,
        notifier: Notifier,
        start: Callable[..., str],
        *,
        pause: Command = None,
        unpause: Command = None,
        end: Command = None,
    ) -> None:
        self._harness, self._registry, self._notifier, self._start = harness, registry, notifier, start
        self._commands = {"pause": pause, "resume": unpause, "stop": end}

    def running(self, session: str) -> bool:
        """Whether the session has a running process, or the harness confirms it live where it keeps none (Cursor)."""
        process = self._harness.process(self._harness.consumer_id(session) or session)
        return process is not None or self._harness.identity().live(session)

    def message(self, session: str, text: str) -> None:
        names = filter(None, {session, self._harness.local_id(session)})
        registration = next(filter(None, (self._registry.get(token(name)) for name in names)), None)
        if registration is None:
            raise SessionRefused(f"{session} has no inbox to post to")
        if not self._notifier.notify(registration, [Line(_SUBJECT, text)]):
            raise SessionRefused(f"{session} did not take the message")

    def start(self, task: str, verb: str) -> str:
        try:
            return self._start(task, verb=verb)
        except StartFailedError as exc:
            raise SessionRefused(str(exc)) from exc

    def pause(self, task: str) -> None:
        self._run("pause", task)

    def resume(self, task: str) -> None:
        self._run("resume", task)

    def stop(self, task: str) -> None:
        self._run("stop", task)

    def _run(self, action: str, task: str) -> None:
        command = self._commands[action]
        if command is None:
            raise SessionRefused(f"this host cannot {action} a session: no [bridge] command is configured for it")
        if not command(task, ""):
            raise SessionRefused(f"the {action} command failed")
