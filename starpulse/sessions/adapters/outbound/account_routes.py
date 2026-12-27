"""Which multiplexer adapter an account's sessions go through: the one place it is chosen, at launch, liveness and
teardown.

A session StarPulse opens through an adapter records it on its row as `<adapter>:<name>`, and only such a session is
asked of the adapter: one a person opened is judged by its harness, as is one on the board's `terminal`.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from sqlalchemy import Engine

from starpulse.event_log import session_tasks
from starpulse.sessions.ports.harness import Account
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AccountRoutes:
    """The adapter of each account that names one, keyed by its harness and name.

    An account that names none runs in the board's `terminal` while the config writes that setting, or while no account
    names an adapter; else it launches nothing.
    """

    adapters: Mapping[tuple[str, str], Multiplexer] = field(default_factory=dict)
    terminal_written: bool = True

    def of(self, account: Account | None) -> Multiplexer | None:
        return self.adapters.get((account.harness, account.name)) if account else None

    def launches(self, account: Account | None) -> bool:
        """Whether a session on `account`, or with None on no account, can be opened at all."""
        return self.of(account) is not None or self.terminal_written or not self.adapters

    def running(self, engine: Engine, session: str) -> bool | None:
        """Whether `session` still runs, as the adapter it was opened through says; None for one opened through none. An
        adapter that cannot tell counts it as running, so no live session is replaced."""
        if not self.adapters or not (row := session_tasks.opened_by(engine, session)):
            return None
        harness, account, terminal = row
        if not (adapter := self.adapters.get((harness, account))):
            return None
        try:
            return adapter.running(terminal.partition(":")[2])
        except MultiplexerError as error:
            logger.warning("cannot tell whether session %s runs: %s", session, error)
            return True

    def gone(self, engine: Engine, local: Callable[[str], bool]) -> Callable[[str], bool]:
        """Whether a session no longer runs: its adapter's answer, else `local`'s."""
        return lambda session: local(session) if (up := self.running(engine, session)) is None else not up

    def ender(
        self, engine: Engine, command: Callable[[str, str], bool] | None, *, idle_only: bool = True
    ) -> Callable[[str, str], bool] | None:
        """What ends a task's sessions: each adapter one was opened through closes it, and `command`, the config's
        `[bridge] end`, runs as it does with no adapter. With `idle_only` a session mid-turn is left to the end its settle
        runs; without it, as for a session the scheduler found gone, it is closed all the same."""
        if not self.adapters:
            return command

        def end(task: str, lane: str = "") -> bool:
            closed = self._close(engine, task, idle_only)
            return (command is None or command(task, lane)) and closed

        return end

    def _close(self, engine: Engine, task: str, idle_only: bool) -> bool:
        rows = [row for row in session_tasks.listed(engine, task) if row.terminal]
        if idle_only and any(row.state in ("working", "stopped") for row in rows):
            return True
        closed = True
        for harness, account, terminal in {(row.harness, row.account, row.terminal) for row in rows}:
            if adapter := self.adapters.get((harness, account)):
                try:
                    adapter.close(terminal.partition(":")[2])
                except MultiplexerError as error:
                    logger.warning("cannot close %s's session: %s", task, error)
                    closed = False
        return closed
