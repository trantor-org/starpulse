"""The event_log shared kernel: the event store, the event log and the read-model framework every context may import.

It imports no context. The history store, summaries and level metrics kept in the log stay in `starpulse.history`.
The names load on first use, so importing a light module of the package loads no database stack.
"""

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import Entry, EventLog
    from starpulse.event_log.schema.schema import store_tables

__all__ = [
    "Entry",
    "EventLog",
    "store_tables",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        module = "schema.schema" if name == "store_tables" else "log.event_log"
        return getattr(importlib.import_module(f"starpulse.event_log.{module}"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
