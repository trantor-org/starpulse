"""The Views a board file declares, checked against what they read.

A View is an entry of the Board file's `views`: a page Template, the REST list and detail read paths it makes with the
filters it sends, and the machines a Card's status line shows. A filter named `state` takes lanes.
"""

from collections.abc import Collection, Mapping
from typing import Any

__all__ = ["check"]


def check(
    views: Mapping[str, Any], reads: Mapping[str, frozenset[str]], machines: Collection[str], lanes: Collection[str]
) -> None:
    """Raise `ValueError` naming each View that reads a path or filter `reads` (each documented GET path and its
    query names) lacks, shows a machine not in `machines`, or filters on a lane not in `lanes`."""
    refused = []
    for name, view in views.items():
        listed = view["list"]
        for path in (listed["path"], view["detail"]):
            if path not in reads:
                refused.append(f"{name}: reads {path}, which the OpenAPI document lacks")
        for key, value in listed.get("filters", {}).items():
            if key not in reads.get(listed["path"], ()):
                refused.append(f"{name}: filters {listed['path']} by {key}, which the OpenAPI document lacks")
            elif key == "state":
                refused += [
                    f"{name}: filters by the lane {lane}, which the board lacks"
                    for lane in ([value] if isinstance(value, str) else value or ())
                    if lane not in lanes
                ]
        refused += [
            f"{name}: shows the machine {machine}, which the board lacks"
            for machine in view.get("machines", ())
            if machine not in machines
        ]
    if refused:
        raise ValueError("; ".join(refused))
