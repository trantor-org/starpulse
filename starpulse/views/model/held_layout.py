"""One level's layout, held in memory by the version of what it was worked out from."""

import atexit
import logging
import threading
from collections.abc import Callable, Generator
from concurrent import interpreters
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

type Layout = list[dict[str, Any]]


class HeldLayout:
    def __init__(self) -> None:
        self._held: tuple[str, Layout] | None = None
        self._working = threading.Lock()

    def of(self, version: str, work: Callable[[], Layout]) -> Layout:
        """The layout of `version`, from `work` when another one or none is held; a caller during the work waits for it."""
        with self._working:
            if self._held is None or self._held[0] != version:
                self._held = (version, work())
            return self._held[1]

    def keep(self, version: str, layout: Layout) -> None:
        with self._working:
            self._held = (version, layout)


@dataclass(frozen=True)
class Level:
    """A level of the Star Map the server lays out: the `version` of its inputs and code, the `work` that lays it out and
    where the one served is `held`."""

    name: str
    version: str
    work: Callable[[], Layout]
    held: HeldLayout

    def layout(self) -> Layout:
        return self.held.of(self.version, self.work)


class _Workers:
    """The worker interpreters alive. The exit of this process waits for them to end and starts no more: finalizing while
    a daemon thread starts, runs or ends one can segfault or hang it."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._alive = 0
        self._exiting = False

    @contextmanager
    def one(self) -> Generator[None]:
        with self._changed:
            self._changed.wait_for(lambda: not self._exiting)  # a late daemon thread stays here till the process goes
            self._alive += 1
        try:
            yield
        finally:
            with self._changed:
                self._alive -= 1
                self._changed.notify_all()

    def drain(self) -> None:
        with self._changed:
            self._exiting = True
            self._changed.wait_for(lambda: not self._alive)


_workers = _Workers()
atexit.register(_workers.drain)


def apart(work: Callable[..., Layout], *args: object) -> Layout:
    """`work` run in its own interpreter, under its own GIL: a layout's search takes seconds, and beside a serving Page API
    it would make every other thread wait for the GIL. A worker can fail where this interpreter does not, such as at an
    import, so a failed one leaves the work to this interpreter, where a fault of the work's own raises as itself."""
    with _workers.one():
        interpreter = interpreters.create()
        try:
            return interpreter.call(work, *args)
        except Exception:
            logger.warning("a layout worker interpreter failed: laying out in this one", exc_info=True)
        finally:
            interpreter.close()
    return work(*args)


__all__ = ["HeldLayout", "Layout", "Level", "apart"]
