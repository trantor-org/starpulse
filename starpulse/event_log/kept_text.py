"""The text a worker keeps in the event log for the Page API to relay on `/metrics`."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import Metric
from prometheus_client.parser import text_string_to_metric_families

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.event_log import EventLog


def kept[T](log: EventLog, name: str, kind: type[T]) -> Callable[[], T]:
    """The `kind` last kept under state `name`; empty before any was kept or when the log cannot be read."""

    def read() -> T:
        try:
            _, value = log.state(name)
        except Exception:
            return kind()
        return value if isinstance(value, kind) else kind()

    return read


def kept_text(log: EventLog, name: str) -> Callable[[], str]:
    """The text last kept under state `name`; empty before any was kept or when the log cannot be read."""
    return kept(log, name, str)


def carrying(prior: str) -> Callable[[str], str]:
    """Raises each counter and histogram sample of a text by its value in `prior`, the text a replaced worker left, and
    keeps each series only `prior` has, so a replacement's series neither reset nor drop. A gauge is the text's alone."""
    if not prior:
        return lambda now: now
    carried = [old for old in text_string_to_metric_families(prior) if old.type in ("counter", "histogram")]

    def carry(now: str) -> str:
        families = {family.name: family for family in text_string_to_metric_families(now)}
        for old in carried:
            family = families.setdefault(old.name, Metric(old.name, old.documentation, old.type))
            held = {(s.name, frozenset(s.labels.items())): s for s in family.samples}
            for sample in old.samples:
                key = (sample.name, frozenset(sample.labels.items()))
                held[key] = held[key]._replace(value=held[key].value + sample.value) if key in held else sample
            family.samples = list(held.values())
        return generate_latest(cast("CollectorRegistry", SimpleNamespace(collect=families.values))).decode()

    return carry


def kept_state(log: EventLog, name: str) -> Callable[[], dict[str, Any]]:
    """The mapping last kept under state `name`; empty before any was kept or when the log cannot be read."""
    return kept(log, name, dict)
