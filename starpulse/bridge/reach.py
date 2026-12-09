"""Which held tasks an incident type reaches, from `[bridge.incidents.<type>]`.

A task is in reach when it is in the working lane, the only one a task can wait from, and matches every selector the type
declares: any one of its `kinds` (the task's `kind` field) and any one of its `areas` (`area-*` labels).
"""

from typing import Any

from starpulse.event_log.incident_scope import Reach


def parse_reach(table: dict[str, Any]) -> dict[str, Reach]:
    """The reach of each incident type; a type that declares no selector raises `ValueError`, since it would reach every
    session."""
    reach = {
        kind: Reach(*(tuple(selectors.get(name, ())) for name in ("kinds", "areas")))
        for kind, selectors in table.items()
    }
    for kind, found in reach.items():
        if not (found.kinds or found.areas):
            raise ValueError(f"incidents.{kind} declares no kinds or areas, so it would reach every session")
    return reach
