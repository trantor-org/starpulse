"""The session host over a harness adapter: its inbox notifier, its freeze and its stop."""

import logging
from collections.abc import Callable, Mapping, Sequence
from uuid import uuid4

from starpulse.event_log.sessions import typed_prompts
from starpulse.event_log.tasks.incident_scope import token
from starpulse.sessions.adapters.outbound.account_routes import Holding
from starpulse.sessions.adapters.outbound.registry import Registry
from starpulse.sessions.ports.harness import (
    ACTION_ABILITIES,
    NO_MACHINE,
    Account,
    Reach,
    SessionHarness,
    runs_on_machine,
)
from starpulse.sessions.ports.multiplexer import NO_REACH, Multiplexer, MultiplexerError, SessionReach
from starpulse.sessions.ports.notify import Line, Notifier
from starpulse.sessions.ports.session import SessionRefused

logger = logging.getLogger(__name__)
_SUBJECT = "starpulse.policy.message"


class HarnessHost:
    """`others` maps each other harness's name to its `local_id`, to tell its sessions from ones that ended.

    `holding` answers a session on an account an adapter reaches, which freezes and stops on that adapter's machine, and
    `task_routes` the adapters of a task's sessions, with the sessions none reaches. Both are given what reads the settings folder a session registered
    from, which tells the account of one whose row names none. `machine_of`, given that folder, is the account and
    adapter of a session whose transcript is on the account's machine."""

    def __init__(
        self,
        harness: SessionHarness,
        registry: Registry,
        notifier: Notifier,
        *,
        others: Mapping[str, Callable[[str], str]] | None = None,
        can_watch: Callable[[str], bool] = lambda session: True,
        queue: Callable[[str, str], bool] = lambda session, text: False,
        routes: SessionReach = NO_REACH,
        reach: Reach = NO_MACHINE,
        holding: Callable[[str, Callable[[str], str | None]], Holding | None] = lambda session, config_dir_of: None,
        task_routes: Callable[
            [str, Callable[[str], str | None]], tuple[Sequence[Multiplexer], Sequence[str]]
        ] = lambda task, config_dir_of: ((), ()),
        machine_of: Callable[[str, str | None], tuple[Account, Multiplexer] | None] = lambda session, config_dir: None,
        hand_over: Callable[[str, Sequence[Line]], bool | None] = lambda session, lines: None,
    ) -> None:
        """`hand_over` takes a message for an ended task session in place of a resume, answering as `Ended` does."""
        self._machine_of = machine_of
        self._harness, self._registry, self._notifier = harness, registry, notifier
        self._routes, self._reach = routes, reach
        self._others = others or {}
        self._can_watch = can_watch
        self._queue = queue
        self._holding, self._task_routes = holding, task_routes
        self._hand_over = hand_over

    def can_watch(self, session: str) -> bool:
        return self._can_watch(session)

    def running(self, session: str) -> bool:
        """Whether the harness confirms the session live, here or on the machine `reach` finds for it; as its account's
        adapter says for a session one opened."""
        live = self._harness.identity().live
        return self._routes.runs(session, lambda each: live(each) or runs_on_machine(self._harness, each, self._reach))

    def user_wrote_at(self, session: str, since: float) -> float | None:
        if (at := typed_prompts.typed_at(self._registry.directory, session, since)) is not None:
            return at
        if (machine := self._machine_of(session, self.config_dir(session))) is None:
            return self._harness.user_wrote_at(session, since)
        account, route = machine
        try:
            return self._harness.user_wrote_through(session, route, account.env, since=since)
        except MultiplexerError as error:  # a machine that does not answer takes no message either
            logger.warning("cannot tell whether the user wrote in session %s: %s", session, error)
            return None

    def message(self, session: str, text: str) -> None:
        self._needs("send_message")
        if (registration := self._registry.get(token(session))) is None:
            # a session just launched registers only once its startup hook runs: the bridge holds its line until then
            if self.running(session) and self._queue(session, text):
                return
            raise SessionRefused(f"{session} has no inbox to post to")
        refused = f"{session} did not take the message"

        def ended(lines: Sequence[Line]) -> bool | None:
            # held lines keep the newest of a subject, and each message is to be told
            return self._hand_over(session, [Line(f"{line.subject}.{uuid4().hex}", line.text) for line in lines])

        try:
            taken = self._notifier.notify(registration, [Line(_SUBJECT, text)], ended)
        except MultiplexerError as down:
            raise SessionRefused(f"{refused}: {down}") from down
        if not taken:
            raise SessionRefused(refused)

    def config_dir(self, session: str) -> str | None:
        """The settings folder `session` registered from, empty for the default one; None when it said none."""
        return registration.config_dir if (registration := self._registry.get(token(session))) else None

    def pause(self, task: str, holder: str) -> None:
        """A holder with no running process has nothing to halt, unless another harness runs it. It is halted on its
        account's machine, where a session an adapter opened whose processes are not found is refused."""
        far = self._holding(holder, self.config_dir) if holder else None
        if far and far.harness != self._harness.name:
            raise SessionRefused(f"{holder} is a {far.harness} session, which {self._harness.name} cannot freeze")
        self._needs("freeze")
        if not holder or (far and far.ended):
            return
        if not (far and far.name) and not self.running(holder):
            self._refuse_other_harness(holder, "freeze")
            return
        if not far:
            raise SessionRefused(f"{holder} is on no account a multiplexer adapter reaches, so it cannot be frozen")
        try:
            self._harness.freeze_through(task, far.ids, far.route)
        except OSError as exc:
            raise SessionRefused(f"the freeze failed: {exc}") from exc

    def resume(self, task: str) -> None:
        """Thaw on the machine of each account the task's sessions run on. A running session no adapter reaches is
        refused, as nothing was thawed for it."""
        self._needs("thaw")
        routes, unreached = self._task_routes(task, self.config_dir)
        failed = [f"{each} is on no account a multiplexer adapter reaches" for each in unreached if self.running(each)]
        for route in routes:
            try:
                self._harness.thaw_through(task, route)
            except OSError as exc:
                failed.append(str(exc))
        if failed:
            raise SessionRefused(f"the thaw failed: {'; '.join(failed)}")

    def stop(self, session: str) -> None:
        """One running on this machine is ended here, any other through its account's adapter, which closes only a
        session StarPulse opened: one a person opened there is refused. With no adapter, a session with no running process
        has nothing to end, unless another harness runs it."""
        self._needs("stop")
        if running := self._harness.running_session(session):
            self._harness.stop(running)
            return
        if not (far := self._holding(session, self.config_dir)):
            self._refuse_other_harness(session, "stop")
            if runs_on_machine(self._harness, session, self._reach):
                raise SessionRefused(f"{session} runs on its account's machine, where no adapter can stop it")
        elif not far.name:
            raise SessionRefused(f"{session} was not opened by StarPulse, so its account's adapter cannot stop it")
        else:
            try:
                far.route.close(far.name)
            except MultiplexerError as exc:
                raise SessionRefused(f"the stop failed: {exc}") from exc

    def _refuse_other_harness(self, session: str, verb: str) -> None:
        """Refuse to `verb` a session another harness runs."""
        if other := next((name for name, local_id in self._others.items() if local_id(session)), None):
            raise SessionRefused(f"{session} is a {other} session, which {self._harness.name} cannot {verb}")

    def _needs(self, action: str) -> None:
        if (ability := ACTION_ABILITIES[action]) not in self._harness.abilities:
            raise SessionRefused(f"{self._harness.name} cannot do this: it has no {ability} ability")
