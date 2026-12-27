"""The environment variables that set the config: each setting that holds one value is also read from a variable named
for it, which wins over the file. `config_model` says which those are, in `ConfigFile` and, for the tables another
module parses, `PARSED_VALUES`; a list or a table of rows is none."""

import logging
from collections.abc import Iterator, Mapping
from typing import Any

from starpulse.runtime.config_file import PREFIX, variable
from starpulse.runtime.config_model import PARSED_VALUES, ConfigFile

logger = logging.getLogger(__name__)


def settings() -> dict[str, tuple[tuple[str, ...], str]]:
    """Each one-value setting by its variable: its path in the file, and its type as JSON Schema names it."""
    schema = ConfigFile.model_json_schema()
    parsed = [((*table, key), kind) for table, keys in PARSED_VALUES.items() for key, kind in keys.items()]
    return {variable(*path): (path, kind) for path, kind in [*_one_value(schema, schema["$defs"], ()), *parsed]}


def _one_value(node: dict, defs: dict, path: tuple[str, ...]) -> Iterator[tuple[tuple[str, ...], str]]:
    if "anyOf" in node:
        node = next(option for option in node["anyOf"] if option != {"type": "null"})
    if "$ref" in node:
        node = defs[node["$ref"].rsplit("/", 1)[-1]]
    if "properties" in node:
        for key, child in node["properties"].items():
            yield from _one_value(child, defs, (*path, key))
    elif keys := node.get("propertyNames", {}).get("enum"):  # a table per fixed name, such as `[worker_memory.api]`
        for key in keys:
            yield from _one_value(node["additionalProperties"], defs, (*path, key))
    elif node["type"] not in ("array", "object"):
        yield path, node["type"]


def _value(text: str, kind: str) -> object:
    """`text` as the file would hold it; text that spells no `kind` is left for the model to refuse."""
    if kind == "boolean":
        return {"true": True, "false": False}.get(text, text)
    try:
        return {"integer": int, "number": float}.get(kind, str)(text)
    except ValueError:
        return text


def _lay(table: Any, path: tuple[str, ...], value: object) -> None:
    *tables, key = path
    for name in tables:
        table = table.setdefault(name, {})
        if not isinstance(table, dict):
            return  # the model refuses the file's own shape
    table[key] = value


def overlay(raw: dict[str, Any], environ: Mapping[str, str]) -> dict[str, Any]:
    """Lay each setting's variable over `raw`, in place, and return it. A variable with the prefix that names no setting
    is logged by name, never with its value; an empty one is unset."""
    given = sorted(name for name in environ if name.startswith(PREFIX))
    if not given:
        return raw
    known = settings()
    for name in given:
        if name not in known:
            logger.warning("%s names no setting and is ignored", name)
        elif environ[name]:
            path, kind = known[name]
            _lay(raw, path, _value(environ[name], kind))
    return raw
