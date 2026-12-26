"""The steps of one board write, timed so a slow write logs which step held the time.

A write route times its write with `timed`; the board code it runs marks the end of each step with `step`, a no-op
outside a timed write. A write that took `SLOW_WRITE_S` or more logs one `slow_write` line with the seconds of each
step, from its arrival: `queue` (reading a short body, then waiting for a worker thread), then each step marked, then `answer` (encoding it).
`timed` hands its caller the steps, so the web layer observes every write in a metric.
"""

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

logger = logging.getLogger(__name__)

#: A write that takes this many seconds or more, from its arrival to its answer, logs its `slow_write` line.
SLOW_WRITE_S = 5.0

_STEPS: ContextVar[list[tuple[str, float]] | None] = ContextVar("write_steps", default=None)


def step(name: str) -> None:
    """Mark the end of the step `name` of the write running in this context, if one is timed."""
    if (steps := _STEPS.get()) is not None:
        steps.append((name, time.monotonic()))


@contextmanager
def timing() -> Iterator[list[tuple[str, float]]]:
    """The steps marked inside the block, each as its name and the monotonic time it ended."""
    steps: list[tuple[str, float]] = []
    token = _STEPS.set(steps)
    try:
        yield steps
    finally:
        _STEPS.reset(token)


def spans(arrived: float, steps: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """Each of `steps` as its name and the seconds it took, from the end of the one before or from `arrived`."""
    starts = [arrived, *(at for _, at in steps)]
    return [(name, at - start) for (name, at), start in zip(steps, starts, strict=False)]


@contextmanager
def timed(route: str, arrived: float) -> Iterator[list[tuple[str, float]]]:
    """Time the write to `route` that arrived at the monotonic time `arrived`, logging it when it is slow; the block gets
    its steps, whole once it exits."""
    with timing() as steps:
        step("queue")
        try:
            yield steps
        finally:
            step("answer")
            total = steps[-1][1] - arrived
            if total >= SLOW_WRITE_S:
                spent = " ".join(f"{name}_s={seconds:.3f}" for name, seconds in spans(arrived, steps))
                logger.warning("slow_write route=%s total_s=%.3f %s", route, total, spent)
