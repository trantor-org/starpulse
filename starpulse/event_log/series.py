"""The `starpulse_*` series this process serves on its `/metrics`: the registries it counts in and the figures it draws.

Each process counts in its own memory and serves what it counts, so a counter starts at zero when its process is
replaced. No `_created` series is served."""

from collections.abc import Callable, Collection

from prometheus_client import REGISTRY, CollectorRegistry, disable_created_metrics, generate_latest
from prometheus_client.registry import Collector

__all__ = ["draw", "exposition", "registry"]

disable_created_metrics()
_held: dict[str, CollectorRegistry] = {}
_drawn: dict[str, Callable[[], str]] = {}


class _Default(Collector):
    """The `starpulse_*` series counted in prometheus_client's own registry, which also holds the interpreter's."""

    def collect(self):  # noqa: ANN201 - prometheus_client's own collector type
        return (family for family in REGISTRY.collect() if family.name.startswith("starpulse_"))


def registry(name: str) -> CollectorRegistry:
    """A new registry for the series of `name`. It takes the place of the one `name` held, so what a context builds again
    serves its new counts only, never one family twice."""
    _held[name] = made = CollectorRegistry()
    return made


def draw(name: str, figures: Callable[[], str]) -> None:
    """Serve the text `figures` answers, asked at each exposition, in place of what `name` drew before."""
    _drawn[name] = figures


def exposition(skip: Collection[str] = ()) -> str:
    """The text of every series this process counts but those of the `skip` names, and every figure it draws."""
    registries = [_Default(), *(held for name, held in list(_held.items()) if name not in skip)]
    return "".join(
        [*(generate_latest(held).decode() for held in registries), *(figures() for figures in list(_drawn.values()))]
    )
