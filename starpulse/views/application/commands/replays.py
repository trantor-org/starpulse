"""The answers of writes a client may send again, kept by the key the client chose for the send.

A client that times out on a create cannot tell whether it was filed. It sends the create again with the same
key, and the server answers the first create's answer rather than filing a second task or doc.

The keys are held in memory, so a restart forgets them. A create is then known again by what was stored: a task by its
session and title, a doc by its title and owner, filed within `AGAIN_WITHIN_S`.
"""

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Generator
from concurrent.futures import Future
from contextlib import contextmanager
from typing import Any

__all__ = ["AGAIN_WITHIN_S", "Replays", "again_since"]

#: How long after it was filed a task or doc still answers a create sent again, in seconds.
AGAIN_WITHIN_S = 3600


def again_since() -> float:
    """The oldest time, epoch seconds, a task or doc a create sent again answers was filed."""
    return time.time() - AGAIN_WITHIN_S

class Replays:
    """The answer of each write run under a key, the oldest answered one dropped past `kept`; a write still running is
    never dropped. A repeat that arrives while the first still runs waits for it; a write that is refused raises and is not kept, so its repeat runs."""

    def __init__(self, kept: int = 512) -> None:
        self._kept = kept
        self._lock = threading.Lock()
        self._runs: OrderedDict[str, Future[Any]] = OrderedDict()
        self._scopes = threading.local()

    def run[T](self, key: str | None, work: Callable[[], T]) -> T:
        if key is None:
            return work()
        with self._lock:
            held = self._runs.get(key)
            if held is None:
                held = self._runs[key] = Future()
                owner = True
                answered = [kept for kept, run in self._runs.items() if run.done()]
                for oldest in answered[: max(0, len(self._runs) - self._kept)]:
                    del self._runs[oldest]
            else:
                owner = False
        if not owner:
            return held.result()
        try:
            answer = work()
        except BaseException as exc:
            self._drop(key, held)
            held.set_exception(exc)
            raise
        held.set_result(answer)
        if (scope := getattr(self._scopes, "keys", None)) is not None:
            scope.append((key, held))
        return answer

    @contextmanager
    def scoped(self) -> Generator[None]:
        """A block whose answers, those this thread's `run` gave inside it, are forgotten when it raises: a write that
        rolled back answers nothing to its repeat, which runs again."""
        outer = getattr(self._scopes, "keys", None)
        self._scopes.keys = made = []
        try:
            yield
        except BaseException:
            for key, held in made:
                self._drop(key, held)
            raise
        finally:
            self._scopes.keys = outer

    def _drop(self, key: str, held: Future[Any]) -> None:
        with self._lock:
            if self._runs.get(key) is held:
                del self._runs[key]
