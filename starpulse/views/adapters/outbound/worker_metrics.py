"""The series the `serve` processes count with prometheus_client, served on the Page API's `/metrics`.

`serve` gives every process it starts one directory (`ENV`, prometheus_client's `PROMETHEUS_MULTIPROC_DIR`), so each
counter, histogram and gauge lives in files there and a scrape sums them over every process, one that exited included
(`MultiProcessCollector`): a counter runs on across a child's restart until `serve` itself restarts. A gauge
another process sets reads as the value set last (`multiprocess_mode="mostrecent"`). Multiprocess mode serves no
`_created` series.

A family another endpoint serves, or this process renders from its own registry, is left out: `skip` names them, and
that endpoint takes its own from the same files with `only`. With no directory, as under a bare `starpulse worker api`,
nothing is served.
"""

import os
from collections.abc import Callable, Iterable

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.multiprocess import MultiProcessCollector
from prometheus_client.parser import text_string_to_metric_families
from prometheus_client.registry import Collector

__all__ = ["ENV", "families", "metrics_of"]

ENV = "PROMETHEUS_MULTIPROC_DIR"


class _Kept(Collector):
    def __init__(self, path: str, skip: frozenset[str], only: frozenset[str] | None) -> None:
        self._files = MultiProcessCollector(None, path)
        self._skip, self._only = skip, only

    def collect(self):  # noqa: ANN201 - prometheus_client's own collector type
        return [
            family
            for family in self._files.collect()
            if family.name not in self._skip and (self._only is None or family.name in self._only)
        ]


def families(*texts: str) -> set[str]:
    """The names of the families the Prometheus `texts` hold, as prometheus_client names them (a counter's without
    `_total`)."""
    return {family.name for text in texts for family in text_string_to_metric_families(text)}


def metrics_of(skip: Iterable[str] = (), *, only: Iterable[str] | None = None) -> Callable[[], str]:
    """The text of every family the `serve` processes counted but `skip`, or of the `only` ones; empty without the
    directory."""
    if not (path := os.environ.get(ENV)):
        return lambda: ""
    registry = CollectorRegistry(auto_describe=False)
    registry.register(_Kept(path, frozenset(skip), None if only is None else frozenset(only)))
    return lambda: generate_latest(registry).decode()
