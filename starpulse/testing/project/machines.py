"""A machine file read the way a test of a project's own machines needs it: its transition table, document, lanes and stored digests."""

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.machines.machine_store import MachineStore
from starpulse.machine_engine import describe, load_machine
from starpulse.machine_engine.adapters.machine_files import read_document, read_shared
from starpulse.machine_engine.model.machine_namespace import definition_of
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.machine_engine.model.transitions import Table
from starpulse.runtime.config.loading import Config

__all__ = ["active", "digests", "document", "hidden", "lanes", "shared_document", "table"]


def table(machine_file: Path) -> Table:
    """The transitions of the machine `machine_file` declares: `place(states, event)`, `target(state, event)`, `steps` and `moves`."""
    return Table(describe(load_machine(machine_file).machine))


def document(machine_file: Path) -> dict[str, Any]:
    """The YAML document of `machine_file`, as one file holds it."""
    return read_document(machine_file)


def shared_document(machine_file: Path) -> Mapping[str, Any]:
    """The document of `machine_file` with the states and events it shares from other files."""
    return read_shared(machine_file)


def lanes(board_machine_file: Path) -> list[str]:
    """The lanes the Board machine in `board_machine_file` shows."""
    return list(StateRoles.of_machine(load_machine(board_machine_file)).lanes)


def hidden(board_machine_file: Path) -> set[str]:
    """The states of the Board machine in `board_machine_file` that no lane shows."""
    return set(StateRoles.of_machine(load_machine(board_machine_file)).hidden)


def digests(machine_files: Iterable[Path]) -> dict[str, str]:
    """Each machine of `machine_files` by name, with the digest its definition has."""
    documents = [read_document(path) for path in machine_files]
    return {doc["name"]: definition_of(doc).digest for doc in documents}


def active(config: Config) -> dict[str, str]:
    """Each machine active in the store `config` names, with the hash of its active definition."""
    store = MachineStore(EventLog(str(config.database_url)).engine)
    return {name: str(store.active_hash(name)) for name in store.active_definitions()}
