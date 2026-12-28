"""The built-in host probe: CPU and memory use in percent, read through psutil, so a fresh install needs no monitoring stack.

A probe is any zero-argument callable that answers `{"cpu": percent, "memory": percent}`; the sampler takes another in its place.
"""

import threading
import time
from collections import deque
from collections.abc import Callable

import psutil

from starpulse.contracts.values.store_values import Dimension

WINDOW = 60.0  # seconds of host ticks one CPU reading averages, so a momentary spike does not read as a saturated host
SAMPLE = 1.0  # seconds a fresh reading takes when none was taken for a whole window


def _ticks() -> tuple[float, float]:
    """The host's busy and total CPU ticks since boot, as `psutil.cpu_percent` counts them."""
    times = psutil.cpu_times()
    idle = times.idle + getattr(times, "iowait", 0.0)
    total = sum(times) - getattr(times, "guest", 0.0) - getattr(times, "guest_nice", 0.0)
    return total - idle, total


class LocalProbe:
    """Reads the host's CPU and memory with psutil.

    CPU is the busy share of the ticks over the last `WINDOW` seconds, or since construction while the probe is younger.
    A read after a window with none samples `SAMPLE` seconds afresh, as an average over the gap would hide a busy host.
    """

    def __init__(
        self, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._reading = threading.Lock()  # the threads that start sessions share one probe
        self._marks = deque([(clock(), *_ticks())])
        self._cpu = 0.0

    def __call__(self) -> dict[str, float]:
        with self._reading:
            return self._read()

    def _read(self) -> dict[str, float]:
        now = self._clock()
        if now - self._marks[-1][0] > WINDOW:
            self._marks = deque([(now, *_ticks())])
            self._sleep(SAMPLE)
            now = self._clock()
        busy, total = _ticks()
        self._marks.append((now, busy, total))
        while (
            len(self._marks) > 2 and self._marks[1][0] <= now - WINDOW
        ):  # keep the newest mark at or before the window's start
            self._marks.popleft()
        _, base_busy, base_total = self._marks[0]
        if total > base_total:
            self._cpu = min(
                100.0, max(0.0, 100.0 * (busy - base_busy) / (total - base_total))
            )  # a tick counter can step back
        return {Dimension.CPU: self._cpu, Dimension.MEMORY: psutil.virtual_memory().percent}
