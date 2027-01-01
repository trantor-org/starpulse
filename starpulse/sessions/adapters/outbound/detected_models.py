"""Each harness's models, as its own program last listed them.

A listing takes seconds and may reach the vendor, so no read waits for one: it answers the last list, and a thread reads
it again once it is past its age. Until the first list arrives, a harness's models answer as still being read.
"""

import logging
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes
from starpulse.sessions.adapters.outbound.account_start import run_through
from starpulse.sessions.ports.harness import Account, Detected, ModelsUnreadError, SessionHarness
from starpulse.sessions.ports.multiplexer import MultiplexerError

logger = logging.getLogger(__name__)
#: Seconds a list is answered before it is read again; a list that could not be read is tried again much sooner.
_KEPT_S, _UNREAD_KEPT_S = 3600.0, 60.0


class DetectedModels:
    """The models of each of `harnesses`, by name: listed on the first of its accounts' machines that answers, or by
    `local`, on this one, for a harness no account reaches."""

    def __init__(
        self,
        harnesses: Mapping[str, SessionHarness],
        accounts: Sequence[Account],
        routes: AccountRoutes | None,
        *,
        local: Callable[..., Any] = subprocess.run,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._harnesses, self._accounts, self._routes = harnesses, accounts, routes
        self._local, self._clock = local, clock
        self._lock = threading.Lock()
        self._kept: dict[str, tuple[float, Detected]] = {}  # when each was read, and what it read
        self._reading: set[str] = set()

    def __call__(self, name: str) -> Detected | None:
        """The models of the harness `name` as last listed, or None for a harness this server has none of."""
        if name not in self._harnesses:
            return None
        with self._lock:
            at, read = self._kept.get(name, (None, Detected(unread="its models are still being read")))
            age = _UNREAD_KEPT_S if read.unread else _KEPT_S
            if name not in self._reading and (at is None or self._clock() - at >= age):
                self._reading.add(name)
                threading.Thread(target=self._read, args=(name,), daemon=True).start()
        return read

    def _read(self, name: str) -> None:
        try:
            read = self._listed(name)
        except Exception as error:  # a thread's error would leave the list "still being read" for good
            logger.warning("cannot read the models of %s", name, exc_info=True)
            read = Detected(unread=str(error))
        with self._lock:
            self._kept[name] = (self._clock(), read)
            self._reading.discard(name)

    def _listed(self, name: str) -> Detected:
        harness, routes = self._harnesses[name], self._routes
        runs = [
            run_through(route, account.env)
            for account in self._accounts
            if account.harness == name and routes and (route := routes.of(account))
        ] or [self._local]
        failed: Exception = ModelsUnreadError("no machine to ask")
        for run in runs:
            try:
                return Detected(tuple(harness.models(run, Path("/"))))
            except (ModelsUnreadError, MultiplexerError, OSError, subprocess.TimeoutExpired) as error:
                failed = error
        raise failed
