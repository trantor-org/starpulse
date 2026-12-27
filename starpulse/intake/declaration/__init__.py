"""What an adapter declares it keeps: the payload paths of each event type it accepts, and the fields of each machine
event it writes, each naming the reader that needs it.

A path is dotted (`pull_request.head.sha`); a list on the way is read element by element; `attributes[event.name]`
keeps the items of an OTLP attribute list whose `key` is named. A path that ends keeps everything under it, so a kept
path must name the reader that needs the whole value there.
"""

import re
from collections.abc import Iterable, Mapping
from typing import Any

__all__ = ["Kept", "project"]

#: Each kept path (or field) to the reader that needs it.
Kept = Mapping[str, str]


_SEGMENT = re.compile(r"([^.\[\]]+)(?:\[([^\]]*)\])?")
_GONE = object()


def _tree(paths: Iterable[str]) -> dict[str, Any]:
    """The paths as nested dicts; an empty one keeps the whole value, and a `[key]` child selects an attribute item."""
    root: dict[str, Any] = {}
    for path in paths:
        node = root
        for name, key in _SEGMENT.findall(path):
            node = node.setdefault(name, {})
            if key:
                node = node.setdefault(f"[{key}]", {})
    return root


def _kept(value: Any, node: dict[str, Any]) -> Any:
    if isinstance(value, list):
        if all(name.startswith("[") for name in node):
            wanted = {name[1:-1] for name in node}
            return [item for item in value if isinstance(item, dict) and item.get("key") in wanted]
        return [found for item in value if (found := _kept(item, node)) not in (_GONE, {}, [])]
    if not isinstance(value, dict):
        return _GONE
    found: dict[str, Any] = {}
    for name, sub in node.items():
        if name not in value:
            continue
        inner = _kept(value[name], sub) if sub else value[name]
        if not sub or inner not in (_GONE, {}, []):
            found[name] = inner
    return found


def project(data: Any, kept: Iterable[str]) -> Any:
    """`data` cut down to the `kept` paths: what is not named is not there, and a branch left empty is dropped."""
    found = _kept(data, _tree(kept))
    return {} if found is _GONE else found
