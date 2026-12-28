"""The session host over a harness adapter: its inbox notifier, its freeze and its stop."""

from collections.abc import Callable, Mapping

from starpulse.event_log.incident_scope import token
from starpulse.sessions.adapters.outbound.registry import Registry
from starpulse.sessions.ports.harness import ACTION_ABILITIES, SessionHarness
from starpulse.sessions.ports.multiplexer import THIS_MACHINE, MultiplexerError, SessionReach
from starpulse.sessions.ports.notify import Line, Notifier
from starpulse.sessions.ports.session import SessionRefused

_SUBJECT = "starpulse.policy.message"


class HarnessHost:
    """`others` maps each other harness's name to its `local_id`, to tell its sessions from ones that ended."""

    def __init__(
        self,
        harness: SessionHarness,
        registry: Registry,
        notifier: Notifier,
        *,
        others: Mapping[str, Callable[[str], str]] | None = None,
        can_watch: Callable[[str], bool] = lambda session: True,
        queue: Callable[[str, str], bool] = lambda session, text: False,
        routes: SessionReach = THIS_MACHINE,
    ) -> None:
        self._harness, self._registry, self._notifier = harness, registry, notifier
        self._routes = routes
        self._others = others or {}
        self._can_watch = can_watch
        self._queue = queue

    def can_watch(self, session: str) -> bool:
        return self._can_watch(session)

    def running(self, session: str) -> bool:
        """Whether the session has a running process, or the harness confirms it live where it keeps none (Cursor); as
        its account's adapter says for a session one opened."""
        return self._routes.runs(
            self._harness.consumer_id(session) or session,
            lambda local: self._harness.process(local) is not None or self._harness.identity().live(session),
        )

    def message(self, session: str, text: str) -> None:
        self._needs("send_message")
        names = filter(None, {session, self._harness.local_id(session)})
        registration = next(filter(None, (self._registry.get(token(name)) for name in names)), None)
        if registration is None:
            # a session just launched registers only once its startup hook runs: the bridge holds its line until then
            if self.running(session) and self._queue(session, text):
                return
            raise SessionRefused(f"{session} has no inbox to post to")
        refused = f"{session} did not take the message"
        try:
            taken = self._notifier.notify(registration, [Line(_SUBJECT, text)])
        except MultiplexerError as down:
            raise SessionRefused(f"{refused}: {down}") from down
        if not taken:
            raise SessionRefused(refused)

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
        self._refuse_other_harness(holder, "freeze")

    def resume(self, task: str) -> None:
        self._needs("thaw")
        try:
            self._harness.thaw(task)
        except OSError as exc:
            raise SessionRefused(f"the thaw failed: {exc}") from exc

    def stop(self, session: str) -> None:
        """A session with no running process has nothing to end, unless another harness runs it."""
        self._needs("stop")
        if running := self._harness.running_session(self._harness.consumer_id(session) or session):
            self._harness.stop(running)
            return
        self._refuse_other_harness(session, "stop")

    def _refuse_other_harness(self, session: str, verb: str) -> None:
        """Refuse to `verb` a session another harness runs."""
        if other := next((name for name, local_id in self._others.items() if local_id(session)), None):
            raise SessionRefused(f"{session} is a {other} session, which {self._harness.name} cannot {verb}")

    def _needs(self, action: str) -> None:
        if (ability := ACTION_ABILITIES[action]) not in self._harness.abilities:
            raise SessionRefused(f"{self._harness.name} cannot do this: it has no {ability} ability")
