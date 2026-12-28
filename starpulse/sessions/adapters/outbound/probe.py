"""The built-in host probe: CPU and memory use in percent, read through psutil, so a fresh install needs no monitoring stack.

A probe is any zero-argument callable that answers `{"cpu": percent, "memory": percent}`; the sampler takes another in its place.
"""

import errno
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from itertools import pairwise
from pathlib import Path

import psutil

from starpulse.contracts.values.store_values import Dimension

WINDOW = 60.0  # seconds of host ticks one CPU reading averages, so a momentary spike does not read as a saturated host
SAMPLE = 1.0  # seconds a fresh reading takes when none was taken for a whole window
CGROUP_ROOT = Path("/sys/fs/cgroup")


def _ticks() -> tuple[float, float]:
    """The host's busy and total CPU ticks since boot, as `psutil.cpu_percent` counts them."""
    times = psutil.cpu_times()
    idle = times.idle + getattr(times, "iowait", 0.0)
    total = sum(times) - getattr(times, "guest", 0.0) - getattr(times, "guest_nice", 0.0)
    return total - idle, total


def _group_seconds(group: str) -> float:
    """The CPU seconds control group `group` and those under it have used; zero while it does not exist."""
    try:
        text = (CGROUP_ROOT / group / "cpu.stat").read_text()
    except OSError as gone:  # a slice exists only while something runs in it, and can go between the open and the read
        if gone.errno not in (errno.ENOENT, errno.ENODEV):
            raise
        return 0.0
    return int(dict(line.split() for line in text.splitlines())["usage_usec"]) / 1e6


class LocalProbe:
    """Reads the host's CPU and memory with psutil, leaving the use of the `excluded` control groups out of the CPU.

    CPU is the busy share of the ticks over the last `WINDOW` seconds, or since construction while the probe is younger.
    A read after a window with none samples `SAMPLE` seconds afresh, as an average over the gap would hide a busy host.
    """

    def __init__(
        self,
        excluded: Sequence[str] = (),
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._excluded = excluded
        self._clock = clock
        self._sleep = sleep
        self._reading = threading.Lock()  # the threads that start sessions share one probe
        self._marks = deque([self._mark()])
        self._cpu = 0.0

    def _mark(self) -> tuple[float, float, float, list[float]]:
        """The time, the host's busy and total ticks, and each excluded group's CPU seconds, all counted from boot."""
        return self._clock(), *_ticks(), [_group_seconds(group) for group in self._excluded]

    def __call__(self) -> dict[str, float]:
        with self._reading:
            return self._read()

    def _read(self) -> dict[str, float]:
        mark = self._mark()
        if mark[0] - self._marks[-1][0] > WINDOW:
            self._marks = deque([mark])
            self._sleep(SAMPLE)
            mark = self._mark()
        now, busy, total, _ = mark
        self._marks.append(mark)
        while (
            len(self._marks) > 2 and self._marks[1][0] <= now - WINDOW
        ):  # keep the newest mark at or before the window's start
            self._marks.popleft()
        _, base_busy, base_total, _ = self._marks[0]
        # mark by mark: a group that ends or is made again counts from zero, which takes back no use an earlier mark saw
        excluded = sum(
            max(0.0, used - base)
            for (*_, before), (*_, after) in pairwise(self._marks)
            for base, used in zip(before, after, strict=True)
        )
        if total > base_total:
            self._cpu = min(
                100.0, max(0.0, 100.0 * (busy - base_busy - excluded) / (total - base_total))
            )  # a tick counter can step back
        return {Dimension.CPU: self._cpu, Dimension.MEMORY: psutil.virtual_memory().percent}
