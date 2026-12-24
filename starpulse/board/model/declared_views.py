"""The Views a board file declares, checked against what they read.

A View is an entry of the Board file's `views`: a page Template, the REST list and detail read paths it makes with the
filters it sends, and the machines a Card's status line shows. A filter named `state` takes lanes.
"""

from collections.abc import Collection, Mapping
from typing import Any

__all__ = ["check", "versioned"]

#: The `/api/v1` field and operator of each filter whose name or comparison differs there; any other is `name =`.
_V1_TERMS = {
    "ids": ("id", "="),
    "label": ("labels", ":"),
    "milestone": ("milestoneId", "="),
    "q": ("q", ":"),
    "completeTime": ("completedOn", ">="),
    "archiveTime": ("archivedOn", ">="),
}
#: The query names of an unversioned list that page it.
_PAGING = ("limit", "offset", "cursor")


def versioned(views: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """`views` over the `/api/v1` reads: each path under `/api/v1` and the filters it always sends as one AIP-160
    `filter` string, left out when it sends none."""
    found = {}
    for name, view in views.items():
        listed = view["list"]
        read = {"path": _v1_path(listed["path"])}
        if text := _filter(listed.get("filters") or {}):
            read["filter"] = text
        found[name] = {**view, "list": read, "detail": _v1_path(view["detail"])}
    return found


def _v1_path(path: str) -> str:
    return path if path.startswith("/api/v1/") else path.replace("/api/", "/api/v1/", 1)


def _filter(filters: Mapping[str, Any]) -> str:
    """The fixed values of `filters` as one `filter` string: a list's or a comma-separated value's any one holds. A
    null or an empty list is left to the page, as is the paging, which is no filter."""
    joined = []
    for name, value in filters.items():
        if value is None or value == [] or name in _PAGING:
            continue
        field, op = _V1_TERMS.get(name, (name, "="))
        if name in ("ids", "state") and isinstance(value, str):
            value = value.split(",")
        terms = value if isinstance(value, list) else [value]
        joined.append(" OR ".join(f"{field} {op} {_quoted(term)}" for term in terms))
    return " AND ".join(joined)


def _quoted(value: object) -> str:
    text = str(value).lower() if isinstance(value, bool) else str(value)
    return '"{}"'.format(text.replace("\\", "\\\\").replace('"', '\\"'))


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
