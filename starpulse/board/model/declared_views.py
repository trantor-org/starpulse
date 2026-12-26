"""The Views a board file declares, checked against what they read.

A View is an entry of the Board file's `views`: a page Template, the REST list and detail read paths it makes with the
filters it sends, and the machines a Card's status line shows. A filter named `state` takes lanes.
"""

from collections.abc import Collection, Mapping
from typing import Any

__all__ = ["check", "served"]

#: The operator of each filter field whose term is no `=`.
_OPERATORS = {"labels": ":", "q": ":", "completedOn": ">=", "archivedOn": ">="}


def served(views: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """`views` as the board read sends them: each list's filters as one AIP-160 `filter` string, left out when it sends
    none."""
    found = {}
    for name, view in views.items():
        listed = view["list"]
        read = {"path": listed["path"]}
        if text := _filter(listed.get("filters") or {}):
            read["filter"] = text
        found[name] = {**view, "list": read}
    return found


def _filter(filters: Mapping[str, Any]) -> str:
    """The fixed values of `filters` as one `filter` string: a list's or a comma-separated value's any one holds. A
    null or an empty list is left to the page."""
    joined = []
    for field, value in filters.items():
        if value is None or value == []:
            continue
        if field in ("id", "state") and isinstance(value, str):
            value = value.split(",")
        terms = value if isinstance(value, list) else [value]
        op = _OPERATORS.get(field, "=")
        joined.append(" OR ".join(f"{field} {op} {_quoted(term)}" for term in terms))
    return " AND ".join(joined)


def _quoted(value: object) -> str:
    text = str(value).lower() if isinstance(value, bool) else str(value)
    return '"{}"'.format(text.replace("\\", "\\\\").replace('"', '\\"'))


def check(
    views: Mapping[str, Any], reads: Mapping[str, frozenset[str]], machines: Collection[str], lanes: Collection[str]
) -> None:
    """Raise `ValueError` naming each View that reads a path or filters on a field `reads` (each documented GET path and
    the fields its `filter` takes) lacks, shows a machine not in `machines`, or filters on a lane not in `lanes`."""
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
