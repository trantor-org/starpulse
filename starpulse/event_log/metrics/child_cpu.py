"""`starpulse_child_cpu_seconds_total{child}`: CPU seconds of the Page API process and of the `contexts`, `pulls` and `github` children.

Each of those processes keeps its pid and start time once, at start, in the `state` bucket (`kept`); each scrape reads
that process's CPU time, so no timer samples it and the series is never stale. A child that is gone or replaced under the kept
pid leaves its sample out.
"""

import logging
from collections.abc import Callable
from typing import Any

import psutil

from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket

logger = logging.getLogger(__name__)

#: The map each child keeps its process under, by child.
STATE = "process"
CHILDREN = ("api", "contexts", "pulls", "github")
NAME = "starpulse_child_cpu_seconds_total"


def keep_process(state: Bucket, child: str = "contexts") -> None:
    """Keep this process's pid and start time as the `child` of the CPU metric; a log that cannot be written is logged."""
    me = psutil.Process()
    try:
        kept.keep_entry(state, STATE, child, {"pid": me.pid, "created": me.create_time()})
    except Exception:
        logger.warning("%s: the process was not kept for the CPU metric", child, exc_info=True)


def _kept_cpu(held: Any) -> float | None:
    try:
        process = psutil.Process(held["pid"])
        times = process.cpu_times()
        return times.user + times.system if process.create_time() == held["created"] else None
    except psutil.Error, KeyError, TypeError:
        return None


def metrics_of(state: Bucket) -> Callable[[], str]:
    """The CPU seconds of each kept process, read now; a bucket that cannot be read leaves them out."""

    def read() -> str:
        try:
            held = kept.load_map(state, STATE)
        except Exception:
            logger.warning("child cpu: the kept processes were not read", exc_info=True)
            held = {}
        samples = {child: _kept_cpu(held.get(child)) for child in CHILDREN}
        lines = [f'{NAME}{{child="{child}"}} {cpu}' for child, cpu in samples.items() if cpu is not None]
        header = f"# HELP {NAME} CPU seconds of a StarPulse child process, user plus system\n# TYPE {NAME} counter\n"
        return header + "\n".join(lines) + "\n"

    return read
