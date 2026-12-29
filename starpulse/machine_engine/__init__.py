"""The Machine engine: how a lifecycle machine is defined, compiled, replayed and described, and the loaders that read one from a file."""

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starpulse.machine_engine.adapters.machine_files import (
        DEFAULT_SLE,
        load_machine,
        packaged,
        read_document,
        read_shared,
        validate,
    )
    from starpulse.machine_engine.adapters.mermaid_import import Diagram, Edge, draft_machine, dump, import_file, parse
    from starpulse.machine_engine.model.compiled import (
        Compiled,
        Cue,
        MachineDefinitionError,
        Writer,
        refuse_unlisted,
        role_of,
        writers_of,
    )
    from starpulse.machine_engine.model.graph import (
        Accepted,
        Bypass,
        Incomplete,
        Machine,
        Path,
        Step,
        Verdict,
        bypasses,
        conform,
        dominators,
        fitness,
        replay,
        runs,
        shortest_paths,
        simple_paths,
    )
    from starpulse.machine_engine.model.graph import Violation as TraceViolation
    from starpulse.machine_engine.model.runner import Machine as RunningMachine
    from starpulse.machine_engine.model.runner import State, Transition, machine_class
    from starpulse.machine_engine.model.snapshot import describe, is_workflow, writers
    from starpulse.machine_engine.model.workflow_names import Qualify, qualifier

#: Each name and the module that defines it. They load on first use, so importing one submodule of the context does not
#: load the schema validator, the state-machine library or the database stack the others need.
_EXPORTS = {
    "DEFAULT_SLE": ("starpulse.machine_engine.adapters.machine_files", "DEFAULT_SLE"),
    "load_machine": ("starpulse.machine_engine.adapters.machine_files", "load_machine"),
    "packaged": ("starpulse.machine_engine.adapters.machine_files", "packaged"),
    "read_document": ("starpulse.machine_engine.adapters.machine_files", "read_document"),
    "read_shared": ("starpulse.machine_engine.adapters.machine_files", "read_shared"),
    "validate": ("starpulse.machine_engine.adapters.machine_files", "validate"),
    "Diagram": ("starpulse.machine_engine.adapters.mermaid_import", "Diagram"),
    "Edge": ("starpulse.machine_engine.adapters.mermaid_import", "Edge"),
    "draft_machine": ("starpulse.machine_engine.adapters.mermaid_import", "draft_machine"),
    "dump": ("starpulse.machine_engine.adapters.mermaid_import", "dump"),
    "import_file": ("starpulse.machine_engine.adapters.mermaid_import", "import_file"),
    "parse": ("starpulse.machine_engine.adapters.mermaid_import", "parse"),
    "Accepted": ("starpulse.machine_engine.model.graph", "Accepted"),
    "Bypass": ("starpulse.machine_engine.model.graph", "Bypass"),
    "Incomplete": ("starpulse.machine_engine.model.graph", "Incomplete"),
    "Machine": ("starpulse.machine_engine.model.graph", "Machine"),
    "Path": ("starpulse.machine_engine.model.graph", "Path"),
    "Step": ("starpulse.machine_engine.model.graph", "Step"),
    "Verdict": ("starpulse.machine_engine.model.graph", "Verdict"),
    "bypasses": ("starpulse.machine_engine.model.graph", "bypasses"),
    "conform": ("starpulse.machine_engine.model.graph", "conform"),
    "dominators": ("starpulse.machine_engine.model.graph", "dominators"),
    "fitness": ("starpulse.machine_engine.model.graph", "fitness"),
    "replay": ("starpulse.machine_engine.model.graph", "replay"),
    "runs": ("starpulse.machine_engine.model.graph", "runs"),
    "shortest_paths": ("starpulse.machine_engine.model.graph", "shortest_paths"),
    "simple_paths": ("starpulse.machine_engine.model.graph", "simple_paths"),
    "TraceViolation": ("starpulse.machine_engine.model.graph", "Violation"),
    "Compiled": ("starpulse.machine_engine.model.compiled", "Compiled"),
    "Cue": ("starpulse.machine_engine.model.compiled", "Cue"),
    "MachineDefinitionError": ("starpulse.machine_engine.model.compiled", "MachineDefinitionError"),
    "Writer": ("starpulse.machine_engine.model.compiled", "Writer"),
    "refuse_unlisted": ("starpulse.machine_engine.model.compiled", "refuse_unlisted"),
    "role_of": ("starpulse.machine_engine.model.compiled", "role_of"),
    "writers_of": ("starpulse.machine_engine.model.compiled", "writers_of"),
    "Qualify": ("starpulse.machine_engine.model.workflow_names", "Qualify"),
    "RunningMachine": ("starpulse.machine_engine.model.runner", "Machine"),
    "State": ("starpulse.machine_engine.model.runner", "State"),
    "Transition": ("starpulse.machine_engine.model.runner", "Transition"),
    "machine_class": ("starpulse.machine_engine.model.runner", "machine_class"),
    "describe": ("starpulse.machine_engine.model.snapshot", "describe"),
    "is_workflow": ("starpulse.machine_engine.model.snapshot", "is_workflow"),
    "qualifier": ("starpulse.machine_engine.model.workflow_names", "qualifier"),
    "writers": ("starpulse.machine_engine.model.snapshot", "writers"),
}

__all__ = [
    "DEFAULT_SLE",
    "Accepted",
    "Bypass",
    "Compiled",
    "Cue",
    "Diagram",
    "Edge",
    "Incomplete",
    "Machine",
    "MachineDefinitionError",
    "Path",
    "Qualify",
    "RunningMachine",
    "State",
    "Step",
    "TraceViolation",
    "Transition",
    "Verdict",
    "Writer",
    "bypasses",
    "conform",
    "describe",
    "dominators",
    "draft_machine",
    "dump",
    "fitness",
    "import_file",
    "is_workflow",
    "machine_class",
    "load_machine",
    "packaged",
    "parse",
    "qualifier",
    "read_document",
    "read_shared",
    "refuse_unlisted",
    "replay",
    "role_of",
    "runs",
    "shortest_paths",
    "simple_paths",
    "validate",
    "writers",
    "writers_of",
]


def __getattr__(name: str) -> object:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module, attr = _EXPORTS[name]
    return getattr(importlib.import_module(module), attr)
