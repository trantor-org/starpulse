"""Read a machine from its YAML file: parse it, validate it against `machine.schema.json`, and compile it.

An error cites the file and the line of the value the schema or the compiler refuses. A file is parsed once per
process until its modification time or size changes, so a test suite that assembles many boards reads each once.
"""

import copy
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from _starpulse_machines import checked, read

from starpulse.contracts.values.spelling import respelled
from starpulse.machine_engine.model.compiled import (
    Compiled,
    MachineDefinitionError,
    compile_document,
)
from starpulse.machine_engine.model.machine_namespace import Definition, definition_of

__all__ = ["DEFAULT_SLE", "definition", "load_machine", "packaged", "validate"]

SCHEMA = json.loads((Path(__file__).parents[1] / "machine.schema.json").read_text())
#: The `sle` of a state that declares none, as the schema publishes it.
DEFAULT_SLE: Mapping[str, int] = SCHEMA["$defs"]["state"]["properties"]["sle"]["default"]


def validate(document: Any) -> None:
    """Refuse a document the published schema rejects."""
    answer = json.loads(checked(json.dumps(document)))
    if "error" in answer:
        raise MachineDefinitionError(answer["error"])


def packaged(name: str) -> Path:
    """The file of the machine `name` that StarPulse ships, in whichever folder of the package holds it."""
    (path,) = Path(__file__).parents[2].glob(f"*/{name}.yaml")
    return path


def load_machine(file: Path) -> Compiled:
    """Compile the machine file at `file`."""
    return compile_document(read_document(file), file)


#: Each read document by resolved path, with the modification time and size it was read at.
_READ: dict[Path, tuple[int, int, dict[str, Any]]] = {}


def read_document(file: Path) -> dict[str, Any]:
    """The validated document at `file`, a copy the caller may change."""
    return copy.deepcopy(read_shared(file))


def read_shared(file: Path) -> Mapping[str, Any]:
    """The validated document at `file` as cached, shared by every reader, so the caller never changes it.

    A read served per request takes this: copying every machine file was about 13 of the 17 ms a `/api/v1/machines/board`
    read took in process on a quiet host.
    """
    try:
        stat = file.stat()
    except OSError:
        return _parse(file)
    cached = _READ.get(file)
    if cached is None or cached[:2] != (stat.st_mtime_ns, stat.st_size):
        cached = _READ[file] = (stat.st_mtime_ns, stat.st_size, _parse(file))
    return cached[2]


def _parse(file: Path) -> dict[str, Any]:
    try:
        text = file.read_text()
    except OSError as error:
        raise MachineDefinitionError(f"{file}: {error}", file) from error
    answer = json.loads(read(text))
    if "error" not in answer:
        return answer["document"]
    if "written" in answer and (document := _as_declared(answer["written"])) is not None:
        return document
    raise MachineDefinitionError(f"{file}: {answer['error']}", file, answer["line"])


def _as_declared(written: Any) -> dict[str, Any] | None:
    """`written` with each fixed value spelled as the schema declares it, when that alone is why `read` refused it;
    else None."""
    document = respelled(SCHEMA, written)
    if document == written or "error" in json.loads(checked(json.dumps(document))):
        return None
    return document


def definition(file: Path) -> Definition:
    """The definition of the machine file at `file`."""
    return definition_of(read_document(file))
