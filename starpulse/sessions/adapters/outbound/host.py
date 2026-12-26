"""The session host over a harness adapter: its inbox notifier, its freeze and the `[bridge]` command that ends one."""

from collections.abc import Callable, Mapping

from starpulse.event_log.incident_scope import token
from starpulse.sessions.adapters.outbound.registry import Registry
from starpulse.sessions.ports.harness import ACTION_ABILITIES, SessionHarness
from starpulse.sessions.ports.notify import Line, Notifier
from starpulse.sessions.ports.session import SessionRefused

#: A command that takes the task and the lane it entered and says whether it exited 0: `SessionHarness.end_with`.
Command = Callable[[str, str], bool] | None
_SUBJECT = "starpulse.policy.message"


class HarnessHost:
    """`others` maps each other harness's name to its `local_id`, to tell its sessions from ones that ended."""

    def __init__(
        self,
        harness: SessionHarness,
        registry: Registry,
        notifier: Notifier,
        *,
        end: Command = None,
        others: Mapping[str, Callable[[str], str]] | None = None,
    ) -> None:
        self._harness, self._registry, self._notifier = harness, registry, notifier
        self._end, self._others = end, others or {}

    def running(self, session: str) -> bool:
        """Whether the session has a running process, or the harness confirms it live where it keeps none (Cursor)."""
        process = self._harness.process(self._harness.consumer_id(session) or session)
        return process is not None or self._harness.identity().live(session)

    def message(self, session: str, text: str) -> None:
        self._needs("send_message")
        names = filter(None, {session, self._harness.local_id(session)})
        registration = next(filter(None, (self._registry.get(token(name)) for name in names)), None)
        if registration is None:
            raise SessionRefused(f"{session} has no inbox to post to")
        if not self._notifier.notify(registration, [Line(_SUBJECT, text)]):
            raise SessionRefused(f"{session} did not take the message")

    def pause(self, task: str, holder: str) -> None:
        """A holder with no running process has nothing to halt, unless another harness runs it."""
        self._needs("freeze")
        if not holder:
            return
        if running := self._harness.running_session(self._harness.consumer_id(holder) or holder):
            try:
                self._harness.freeze(task, running)
            except OSError as exc:
                raise SessionRefused(f"the freeze failed: {exc}") from exc
            return
        if other := next((name for name, local_id in self._others.items() if local_id(holder)), None):
            raise SessionRefused(f"{holder} is a {other} session, which {self._harness.name} cannot freeze")

    def resume(self, task: str) -> None:
        self._needs("thaw")
        try:
            self._harness.thaw(task)
        except OSError as exc:
            raise SessionRefused(f"the thaw failed: {exc}") from exc

    def stop(self, task: str) -> None:
        self._needs("stop")
        if self._end is None:
            raise SessionRefused("this host cannot stop a session: no [bridge] command is configured for it")
        if not self._end(task, ""):
            raise SessionRefused("the stop command failed")

    def _needs(self, action: str) -> None:
        if (ability := ACTION_ABILITIES[action]) not in self._harness.abilities:
            raise SessionRefused(f"{self._harness.name} cannot do this: it has no {ability} ability")
