"""The registries this process counts its `starpulse_*` series in, rendered together for the `/metrics` it serves them on.

A process counts either into the files `serve`'s children share, which the Page API serves
(`views.adapters.outbound.worker_metrics`), or in its own memory, when it serves its own endpoint: then it was started
without `SHARED_DIR_ENV`, and `exposition` is what that endpoint answers. Another module's "the process serves its
counts" means whichever of the two applies."""

import os
from collections.abc import Collection

from prometheus_client import REGISTRY, CollectorRegistry, generate_latest
from prometheus_client.registry import Collector

__all__ = ["SHARED_DIR_ENV", "exposition", "registry"]

#: prometheus_client's `PROMETHEUS_MULTIPROC_DIR`: set, every value this process counts goes to a file there.
SHARED_DIR_ENV = "PROMETHEUS_MULTIPROC_DIR"

_held: dict[str, CollectorRegistry] = {}


class _Default(Collector):
    """The `starpulse_*` series counted in prometheus_client's own registry, which also holds the interpreter's."""

    def collect(self):  # noqa: ANN201 - prometheus_client's own collector type
        return (family for family in REGISTRY.collect() if family.name.startswith("starpulse_"))


def registry(name: str) -> CollectorRegistry:
    """A new registry for the series of `name`. It takes the place of the one `name` held, so what a context builds again
    serves its new counts only, never one family twice."""
    _held[name] = made = CollectorRegistry()
    return made


def exposition(skip: Collection[str] = ()) -> str:
    """The text of every series this process holds but those of the `skip` names; empty while it counts into the shared
    files, which the Page API serves."""
    if os.environ.get(SHARED_DIR_ENV):
        return ""
    registries = [_Default(), *(held for name, held in list(_held.items()) if name not in skip)]
    return "".join(generate_latest(held).decode() for held in registries)  # type: ignore[arg-type]
