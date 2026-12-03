"""The memory a worker is judged on, per OS, read through psutil, and the snapshot a child logs of what holds it.

Linux reads the proportional set size, which divides each page processes share among the processes that map it; macOS
reads the child's own resident size.

`watch` makes SIGUSR2 log one `memory snapshot {json}` line from a thread of its own: the process's unique and swapped
memory, what glibc's allocator holds in use and keeps free, its Python and native threads, its open SQLite files and,
when the child runs under `PYTHONTRACEMALLOC`, its traced Python heap grouped by the source file that allocated it.
Nothing runs until the signal comes, and tracing stays CPython's own opt-in.
"""

import ctypes
import json
import logging
import signal
import sys
import threading
import tracemalloc
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import psutil

logger = logging.getLogger(__name__)

#: The StarPulse project directory: a traced allocation is owned by the innermost frame under it.
_PROJECT = Path(__file__).resolve().parents[2]
_OWNERS = 40
_MB = 1 << 20


def _pss(pid: int) -> int:
    """Proportional bytes of `pid`; psutil falls back to `smaps` on a kernel without the rollup."""
    return psutil.Process(pid).memory_full_info().pss


def _rss(pid: int) -> int:
    """Resident bytes of `pid`."""
    return psutil.Process(pid).memory_info().rss


def memory_reader() -> Callable[[int], int] | None:
    """The memory reader (pid to bytes) for this platform, or None where there is none (Windows)."""
    if sys.platform.startswith("linux"):
        return _pss
    if sys.platform == "darwin":
        return _rss
    return None


class _Mallinfo2(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_size_t)
        for name in (
            "arena",
            "ordblks",
            "smblks",
            "hblks",
            "hblkhd",
            "usmblks",
            "fsmblks",
            "uordblks",
            "fordblks",
            "keepcost",
        )
    ]


def _malloc() -> dict[str, float]:
    try:
        mallinfo2 = ctypes.CDLL("libc.so.6").mallinfo2
    except OSError, AttributeError:
        return {}
    mallinfo2.restype = _Mallinfo2
    info = mallinfo2()
    return {"malloc_in_use_mb": (info.uordblks + info.hblkhd) / _MB, "malloc_free_mb": info.fordblks / _MB}


def _owner(traceback: tracemalloc.Traceback) -> str:
    for frame in reversed(traceback):
        path = Path(frame.filename)
        if path.is_relative_to(_PROJECT):
            return path.relative_to(_PROJECT).with_suffix("").as_posix()
    parts = Path(traceback[-1].filename).parts
    return parts[parts.index("site-packages") + 1] if "site-packages" in parts else Path(parts[-1]).stem


def _traced() -> dict:
    if not tracemalloc.is_tracing():
        return {}
    owners: Counter[str] = Counter()
    for stat in tracemalloc.take_snapshot().statistics("traceback"):
        owners[_owner(stat.traceback)] += stat.size
    return {
        "traced_mb": tracemalloc.get_traced_memory()[0] / _MB,
        "owners": {owner: round(size / _MB, 1) for owner, size in owners.most_common(_OWNERS)},
    }


def snapshot(context: str) -> dict:
    me = psutil.Process()
    full = me.memory_full_info()
    return {
        "context": context,
        "pid": me.pid,
        "uss_mb": full.uss / _MB,
        "swap_mb": getattr(full, "swap", 0) / _MB,
        **_malloc(),
        "threads_python": threading.active_count(),
        "threads_os": me.num_threads(),
        "sqlite_files": sum(1 for f in me.open_files() if f.path.endswith((".db", ".sqlite"))),
        **_traced(),
    }


def _log(context: str) -> None:
    try:
        held = {key: round(value, 1) if isinstance(value, float) else value for key, value in snapshot(context).items()}
        logger.info("memory snapshot %s", json.dumps(held))
    except Exception:
        logger.warning("%s: the memory snapshot failed", context, exc_info=True)


def watch(context: str) -> None:
    """Make SIGUSR2 log what holds this process's memory, from a thread so the signalled thread is not held."""
    if hasattr(signal, "SIGUSR2") and threading.current_thread() is threading.main_thread():
        signal.signal(
            signal.SIGUSR2,
            lambda *_: threading.Thread(target=_log, args=(context,), name="memory-snapshot", daemon=True).start(),
        )
