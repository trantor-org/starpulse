"""The series the `serve` processes without a `/metrics` of their own count with prometheus_client, served on the Page
API's `/metrics`. A child with its own endpoint counts in its memory instead (`event_log.series`).

`serve` gives every process it starts one directory (`ENV`, prometheus_client's `PROMETHEUS_MULTIPROC_DIR`), so each
counter, histogram and gauge lives in files there and a scrape sums them over every process, one that exited included
(`MultiProcessCollector`): a counter runs on across a child's restart until `serve` itself restarts. A gauge
another process sets reads as the value set last (`multiprocess_mode="mostrecent"`). Multiprocess mode serves no
`_created` series.

A scrape first folds the files of exited processes into one file per kind (pid 0), so its cost does not grow with the
processes replaced. Their per-process gauges (`gauge_all`, only `process_threads`, which each endpoint renders from its
own registry) are deleted.

A family this process renders from its own registry is left out: `skip` names them. With no directory, as under a bare
`starpulse worker api`, nothing is served.
"""

import fcntl
import os
from collections import defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.mmap_dict import MmapedDict
from prometheus_client.multiprocess import MultiProcessCollector
from prometheus_client.parser import text_string_to_metric_families
from prometheus_client.registry import Collector

from starpulse.event_log.process_exit import exited

__all__ = ["ENV", "families", "metrics_of"]

ENV = "PROMETHEUS_MULTIPROC_DIR"

#: The file kinds an exited process's values are folded for; `gauge_all` files are only deleted.
_FOLDED = frozenset({"counter", "histogram", "gauge_mostrecent", "gauge_all"})


def _merge(kind: str, files: list[Path], into: Path) -> None:
    """Add the values `files` hold to `into`'s, a `mostrecent` gauge keeping the one set last, and replace it whole."""
    values: dict[str, tuple[float, float]] = {}
    for file in [into, *files] if into.exists() else files:
        for key, value, at, _ in MmapedDict.read_all_values_from_file(str(file)):
            held, held_at = values.get(key, (0.0, 0.0))
            if kind != "gauge_mostrecent":
                values[key] = (held + value, 0.0)
            elif at >= held_at:
                values[key] = (value, at)
    new = into.with_suffix(".tmp")
    new.unlink(missing_ok=True)
    merged = MmapedDict(str(new))
    for key, (value, at) in values.items():
        merged.write_value(key, value, at)
    merged.close()
    new.replace(into)


def _fold(path: Path) -> None:
    """A process killed between a merge and its unlinks leaves files the next scrape adds again."""
    dead: defaultdict[str, list[Path]] = defaultdict(list)
    for file in path.glob("*.db"):
        kind, _, pid = file.stem.rpartition("_")
        if kind in _FOLDED and int(pid) and exited(int(pid)):
            dead[kind].append(file)
    for kind, files in dead.items():
        if kind != "gauge_all":
            _merge(kind, files, path / f"{kind}_0.db")
        for file in files:
            file.unlink()


class _Kept(Collector):
    def __init__(self, path: str, skip: frozenset[str], gauges: bool) -> None:
        self._path, self._files = Path(path), MultiProcessCollector(None, path)
        self._skip, self._gauges = skip, gauges

    def collect(self):  # noqa: ANN201 - prometheus_client's own collector type
        # one scrape at a time, over every process: a read beside a fold would count a value twice, or miss its file
        with (self._path / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            _fold(self._path)
            collected = self._files.collect()
        return [
            family for family in collected if family.name not in self._skip and (self._gauges or family.type != "gauge")
        ]


def families(*texts: str) -> set[str]:
    """The names of the families the Prometheus `texts` hold, as prometheus_client names them (a counter's without
    `_total`)."""
    return {family.name for text in texts for family in text_string_to_metric_families(text)}


def metrics_of(skip: Iterable[str] = (), *, gauges: bool = True) -> Callable[[], str]:
    """The text of every family the `serve` processes counted into the files but `skip`, gauges left out with `gauges`
    false; empty without the directory."""
    if not (path := os.environ.get(ENV)):
        return lambda: ""
    registry = CollectorRegistry(auto_describe=False)
    registry.register(_Kept(path, frozenset(skip), gauges))
    return lambda: generate_latest(registry).decode()
