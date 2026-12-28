"""The run adapters that run as opt-in workers, and the Liveness of each: the process the worker announces in the `state`
bucket."""

import os
import threading
from collections.abc import Callable, Sequence
from types import ModuleType
from typing import TYPE_CHECKING

from starpulse.event_log.state import kept
from starpulse.event_log.wakes.process_exit import ExitWatch, exited

if TYPE_CHECKING:  # annotation only
    from starpulse.event_log.state.bucket import Bucket
    from starpulse.event_log.wakes.wake import StopEvent
    from starpulse.runs.model.config import RunsInstance


def worker_of(adapter: ModuleType) -> str | None:
    """The context of the opt-in worker that runs `adapter`, or None while the supervised `runs` worker does."""
    return getattr(adapter, "WORKER", None)


def followed_by(
    adapters: Sequence[tuple[RunsInstance, ModuleType]], context: str | None
) -> list[tuple[RunsInstance, ModuleType]]:
    """Each instance the worker of `context` runs: with None, the ones no opt-in worker runs."""
    return [(instance, adapter) for instance, adapter in adapters if worker_of(adapter) == context]


#: The map of the `state` bucket keeping each instance's announcement (never under `runs.`, which the run projection reads).
_ANNOUNCED = "opt-in"


def announce(state: Bucket, instance: str, pid: int | None = None, *, ending: bool = False) -> None:
    """Keep the process id that runs `instance`'s worker in `state`, once per start and once more when it is told to end."""
    kept.keep_entry(state, _ANNOUNCED, instance, {"pid": os.getpid() if pid is None else pid, "ending": ending})


class Liveness:
    """Whether the process `instance`'s worker announced is running, read from its exit and never from a clock."""

    def __init__(self, state: Bucket, instance: str, gone: Callable[[int], bool] = exited) -> None:
        self._state = state
        self._key = kept.key(_ANNOUNCED, instance)
        self._instance = instance
        self._gone = gone
        self._read: dict | None = None  # the announcement, held from `follow`'s watch once it runs
        self._lock = threading.RLock()  # a read and a change of `_read` never interleave; `announced` reaches `_kept`

    def _kept(self) -> dict:
        """The announcement: read once, then as `follow` hears it change, since a request asks at every read."""
        with self._lock:
            if self._read is None:
                announced = kept.load(self._state, self._key)
                self._read = announced if isinstance(announced, dict) else {}
            return self._read

    def _pid(self) -> int | None:
        pid = self._kept().get("pid")
        return pid if isinstance(pid, int) else None

    def problem(self) -> str | None:
        """Why the worker counts as down, or None while its process runs."""
        try:
            kept = self._kept()
        except Exception as exc:
            return f"the state bucket cannot be read: {exc}"
        pid = kept.get("pid")
        if not isinstance(pid, int):
            return f"the {self._instance} worker has not reported"
        if not self._gone(pid):
            return None
        return (
            f"the {self._instance} worker was stopped"
            if kept.get("ending")
            else f"the {self._instance} worker (pid {pid}) exited"
        )

    def follow(self, changed: Callable[[], None], stop: StopEvent) -> None:
        """Call `changed` when the announced process exits and when a worker announces itself, on threads until `stop`.
        One that raises is called again."""
        watching: set[int] = set()

        def announced() -> None:
            try:
                with self._lock:
                    self._read = None  # the watch heard a change: the next read takes it
                    pid = self._pid()
            except Exception:
                return
            if pid is not None and pid not in watching:
                watching.add(pid)
                threading.Thread(target=exit_of, args=(pid,), name=f"runs-exit-{self._instance}", daemon=True).start()
            changed()

        def exit_of(pid: int) -> None:
            watch = ExitWatch(pid)
            try:
                watch.wait()
            finally:
                watch.close()
            kept.retried(changed, self._key, stop)

        kept.follow(self._state, self._key, announced, stop)  # calls `announced` once now too
