"""Read a machine from its YAML file: parse it, validate it against `machine.schema.json`, and compile it.

An error cites the file and the line of the value the schema or the compiler refuses. A file is parsed once per
process until its modification time or size changes, so a test suite that assembles many boards reads each once.
"""

import copy
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError, best_match

from starpulse.machine_engine.model.machine_definition import (
    Compiled,
    MachineDefinitionError,
    compile_document,
)
from starpulse.machine_engine.model.machine_namespace import Definition, definition_of
from starpulse.yaml_load import load_yaml

__all__ = ["DEFAULT_SLE", "definition", "load_machine", "packaged", "validate"]

SCHEMA = json.loads((Path(__file__).parents[2] / "schemas" / "machine.schema.json").read_text())
_VALIDATOR = Draft202012Validator(SCHEMA)
#: The `sle` of a state that declares none, as the schema publishes it.
DEFAULT_SLE: Mapping[str, int] = SCHEMA["$defs"]["state"]["properties"]["sle"]["default"]


def _schema_error(document: Any) -> ValidationError | None:
    return best_match(_VALIDATOR.iter_errors(document))


def _describe(error: ValidationError) -> str:
    where = "/".join(str(part) for part in error.absolute_path) or "<root>"
    return f"{where}: {error.message}"


def validate(document: Any) -> None:
    """Refuse a document the published schema rejects."""
    if (error := _schema_error(document)) is not None:
        raise MachineDefinitionError(_describe(error))


def _line_of(text: str, parts: Iterable[str | int]) -> int:
    """The 1-based line of the YAML value at `parts`, or of the deepest enclosing node that exists."""
    node = yaml.compose(text)
    if node is None:
        return 1
    for part in parts:
        if isinstance(node, yaml.MappingNode):
            child = next((value for key, value in node.value if key.value == part), None)
        elif isinstance(node, yaml.SequenceNode) and isinstance(part, int):
            child = node.value[part]
        else:
            child = None
        if child is None:
            break
        node = child
    return node.start_mark.line + 1


def packaged(name: str) -> Path:
    """The file of the machine `name` that StarPulse ships, in whichever folder of the package holds it."""
    (path,) = Path(__file__).parents[2].glob(f"*/{name}.yaml")
    return path


def load_machine(path: Path) -> Compiled:
    """Compile the machine file at `path`."""
    return compile_document(read_document(path), path)


#: Each read document by resolved path, with the modification time and size it was read at.
_READ: dict[Path, tuple[int, int, dict[str, Any]]] = {}


def read_document(path: Path) -> dict[str, Any]:
    """The validated document at `path`, a copy the caller may change."""
    return copy.deepcopy(read_shared(path))


def read_shared(path: Path) -> Mapping[str, Any]:
    """The validated document at `path` as cached, shared by every reader, so the caller never changes it.

    A read served per request takes this: copying every machine file was about 13 of the 17 ms a `/api/machines/board`
    read took in process on a quiet host.
    """
    try:
        stat = path.stat()
    except OSError:
        return _parse(path)
    cached = _READ.get(path)
    if cached is None or cached[:2] != (stat.st_mtime_ns, stat.st_size):
        cached = _READ[path] = (stat.st_mtime_ns, stat.st_size, _parse(path))
    return cached[2]


def _parse(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text()
        document = load_yaml(text)
    except (OSError, yaml.YAMLError) as error:
        mark = getattr(error, "problem_mark", None)
        raise MachineDefinitionError(f"{path}: {error}", path, mark.line + 1 if mark else None) from error
    _spell_on(document)
    if isinstance(document, dict) and "subflows" in document:
        raise MachineDefinitionError(
            f"{path}: `subflows:` is now `submachines:`; rename the key", path, _line_of(text, ["subflows"])
        )
    if watching := _watching(document):
        raise MachineDefinitionError(
            f"{path}: states {watching} declare `waits:`, which the policy DB holds as watches (the `board-watches` policy)",
            path,
            _line_of(text, ["states", watching[0], "waits"]),
        )
    if (error := _schema_error(document)) is not None:
        raise MachineDefinitionError(f"{path}: {_describe(error)}", path, _line_of(text, error.absolute_path))
    return document


def _watching(document: Any) -> list[str]:
    """The states of a machine `document` that still declare `waits`."""
    states = document.get("states") if isinstance(document, dict) else None
    return [
        name
        for name, state in (states.items() if isinstance(states, dict) else ())
        if isinstance(state, dict) and "waits" in state
    ]


def _spell_on(document: Any) -> None:
    """Read a cue's bare `on:` key as the word it is: YAML 1.1 loads it as the boolean `True`."""
    cues = document.get("cues") if isinstance(document, dict) else None
    for cue in cues if isinstance(cues, list) else ():
        if isinstance(cue, dict) and True in cue:
            cue["on"] = cue.pop(True)


def definition(path: Path) -> Definition:
    """The definition of the machine file at `path`."""
    return definition_of(read_document(path))
