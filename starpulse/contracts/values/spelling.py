"""A fixed value in any spelling: case is ignored, and each character that is not a letter or digit reads as `_`."""

import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

__all__ = ["clash", "form", "respelled", "spelled"]


def form(text: str) -> str:
    """The form two spellings of one value share."""
    return re.sub(r"[\W_]", "_", text).casefold()


def spelled(value: str, declared: Iterable[str]) -> str:
    """The one of `declared` that `value` spells, else `value`."""
    declared = tuple(declared)
    if value in declared:
        return value
    asked = form(value)
    return next((each for each in declared if form(each) == asked), value)


def clash(names: Iterable[str]) -> tuple[str, str] | None:
    """Two of `names` that share one form, None when each has its own."""
    seen: dict[str, str] = {}
    for name in names:
        if (first := seen.setdefault(form(name), name)) != name:
            return first, name
    return None


def respelled(schema: Mapping[str, Any], value: Any, defs: Mapping[str, Any] | None = None) -> Any:
    """`value` with each string its JSON `schema` holds to a fixed set spelled as the set declares it; a string the
    schema also takes as free text is left as it is."""
    defs = schema.get("$defs", {}) if defs is None else defs
    arms = list(_arms(schema, defs))
    if isinstance(value, str):
        if any(arm.get("type") == "string" and not {"enum", "const"} & arm.keys() for arm in arms):
            return value
        return spelled(value, _declared(arms))
    if isinstance(value, list):
        items = [arm["items"] for arm in arms if "items" in arm]
        return [respelled({"anyOf": items}, each, defs) for each in value] if items else value
    return _object(arms, value, defs) if isinstance(value, dict) else value


# The schemas `schema` may be read as: its references and unions opened, a tagged union left for its tag to choose.
def _arms(schema: Mapping[str, Any], defs: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    if "$ref" in schema:
        yield from _arms(defs[schema["$ref"].rsplit("/", 1)[1]], defs)
        return
    branches = [*schema.get("anyOf", ()), *schema.get("oneOf", ()), *schema.get("allOf", ())]
    if "discriminator" in schema or not branches:
        yield schema
        return
    for branch in branches:
        yield from _arms(branch, defs)


def _declared(arms: Iterable[Mapping[str, Any]]) -> list[str]:
    return [each for arm in arms for each in arm.get("enum", [arm.get("const")]) if isinstance(each, str)]


def _object(arms: list[Mapping[str, Any]], value: dict[str, Any], defs: Mapping[str, Any]) -> dict[str, Any]:
    chosen: list[Mapping[str, Any]] = []
    for arm in arms:
        if (tagged := arm.get("discriminator")) is None:
            chosen.append(arm)
        elif isinstance(tag := value.get(name := tagged["propertyName"]), str):
            tag = spelled(tag, tagged["mapping"])
            value = {**value, name: tag}
            if tag in tagged["mapping"]:
                chosen.extend(_arms({"$ref": tagged["mapping"][tag]}, defs))
    keys = _declared(each for arm in chosen for each in _arms(arm.get("propertyNames", {}), defs))
    made: dict[str, Any] = {}
    for key, held in value.items():
        fields = [
            found
            for arm in chosen
            if isinstance(found := arm.get("properties", {}).get(key, arm.get("additionalProperties")), dict)
        ]
        name = spelled(key, keys)
        made[key if name in value else name] = respelled({"anyOf": fields}, held, defs) if fields else held
    return made
