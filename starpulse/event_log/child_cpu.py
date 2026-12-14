"""`starpulse_child_cpu_seconds_total{child}`: CPU seconds of the Page API process and of the `contexts`, `pulls` and `github` children.

Each of those children keeps its pid and start time once, at start, in the `state` bucket (`kept`); the Page API reads
that process's CPU time at each
scrape, so no timer samples it and the series is never stale. A child that is gone or replaced under the kept
pid leaves its sample out.
"""

import logging
from collections.abc import Callable
from typing import Any

import psutil

from starpulse.event_log import kept
from starpulse.event_log.bucket import Bucket

logger = logging.getLogger(__name__)

#: The map each child keeps its process under, by child.
STATE = "process"
CHILDREN = ("contexts", "pulls", "github")
NAME = "starpulse_child_cpu_seconds_total"


def keep_process(state: Bucket, child: str = "contexts") -> None:
    """Keep this process's pid and start time as the `child` for the Page API; a log that cannot be written is logged."""
    me = psutil.Process()
    try:
        kept.keep_entry(state, STATE, child, {"pid": me.pid, "created": me.create_time()})
    except Exception:
        logger.warning("%s: the process was not kept for the CPU metric", child, exc_info=True)


def _cpu(process: psutil.Process) -> float:
    times = process.cpu_times()
    return times.user + times.system


def _kept_cpu(held: Any) -> float | None:
    try:
        process = psutil.Process(held["pid"])
        return _cpu(process) if process.create_time() == held["created"] else None
    except psutil.Error, KeyError, TypeError:
        return None


def metrics_of(state: Bucket) -> Callable[[], str]:
    """The CPU seconds of this process as `api` and of each kept child process, read now; a bucket that cannot be read
    leaves the children out."""

    def read() -> str:
        try:
            held = kept.load_map(state, STATE)
        except Exception:
            logger.warning("child cpu: the kept processes were not read", exc_info=True)
            held = {}
        samples = {"api": _cpu(psutil.Process()), **{child: _kept_cpu(held.get(child)) for child in CHILDREN}}
        lines = [f'{NAME}{{child="{child}"}} {cpu}' for child, cpu in samples.items() if cpu is not None]
        header = f"# HELP {NAME} CPU seconds of a StarPulse child process, user plus system\n# TYPE {NAME} counter\n"
        return header + "\n".join(lines) + "\n"

    return read
