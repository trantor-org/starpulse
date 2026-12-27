"""A compiled machine: what `machine_engine`'s rules make of a YAML definition.

A machine is declared in YAML and validated against `machine.schema.json`, the
published schema. States carry `initial` or `final`, or an optional `role` of the owner's role list that `role_of`
answers by state, so code reads roles and never a deployment's state names; each event lists
transitions from one or more states to one state. A guard is a `when:` field match on the event that fires the
transition (`equals`, `in`, `exists`). Config holds no expressions or code, so a shared definition is never executable.

A machine composes with another through `submachines:`, each naming a state, a sibling machine file's stem and the
events that machine's final states fire; the loader compiles each file on its own.

A state lists no `waits`: the facts the task actor watches, and the event each fires, are rows of the policy DB, and
the loader refuses a file that still declares them.

A top-level `source:` names the third party that moves the machine; StarPulse only observes it, and the snapshot
carries the name so the page can draw it apart from a machine its own actors move.

A transition may carry a `cite:` (the `skill` and the `quote` of its sentence that sends a session down it); the
compiled class keeps it by `(source, event, target)` in `citations`, and the page and `machine show` draw it.

A top-level `writers:` block names, per event, who fires it: each entry is an
`actor` (`agent`, `operator`, or a workflow as `<instance>/<workflow>`) and
the `trigger` it fires through. `refuse_unlisted` refuses a workflow no
configured adapter lists, and the compiler refuses an `agent` writer of an event
into a final state whose trigger is prose rather than a command or tool a
session's transcript shows. An empty list (`EVENT: []`) says nothing sends the event, and a policy naming it is
refused.

A definition the compiler refuses names its fault: not exactly one initial state, a transition naming an undeclared
state, a state no route from the initial state reaches, a transition out of a final state, a non-final state with no
outgoing transition, or a non-final state with no path to a final state.

The crate in `machine_engine/rules` compiles and refuses a definition; this wraps its tables as a `runner.Machine`, so
`machine_engine`'s paths, replay and guard replay run on it.
"""

import json
import logging
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from _starpulse_machines import compiled

from starpulse.machine_engine.model.runner import Machine, State, Transition, field_matches, machine_class

_LOG = logging.getLogger(__name__)

__all__ = [
    "Compiled",
    "Cue",
    "MachineDefinitionError",
    "Writer",
    "field_matches",
    "refuse_unlisted",
    "role_of",
    "writers_of",
]

#: The top-level keys that only change how the page draws a machine.
DRAWING = ("type", "parents", "tiers", "main_line", "rests", "submachines", "launches", "next", "star_map", "views")
#: The fact kinds a lane's watch may name: what the task actor derives from a task's pull request, dependencies and criteria.
WAIT_FACTS = (
    "merged_finished",
    "finished",
    "pr_closed_unmerged",
    "pr_ready",
    "sign_off_owed",
    "proof_awaited",
    "pr_failing",
    "pr_draft",
    "pr_conflicting",
    "phase_resumed",
    "operator_pushback",
    "wait_requested",
    "ask_requested",
    "archive_requested",
    "close_requested",
    "freeze_requested",
    "unfreeze_requested",
    "move_requested",
    "deps_done",
    "deps_done_with_pr",
    "deps_done_asked",
    "deps_done_unasked",
    "deps_unresolved",
    "answer_recorded",
    "criteria_met",
    "owner_stale",
    "overdue",
)


class MachineDefinitionError(ValueError):
    """A machine file the schema or the compiler refuses: `file` is the one to blame and `line` where in it, when known."""

    def __init__(self, message: str, file: Path | None = None, line: int | None = None) -> None:
        super().__init__(message)
        self.file = file
        self.line = line


@dataclass(frozen=True)
class Writer:
    """Who fires a machine event: an `actor` and the `trigger` it fires through."""

    actor: str
    trigger: str


@dataclass(frozen=True)
class Cue:
    """A workflow `dag` an `event` cues, `on` the occasion the page names. `resolves` (how a failure of it clears) and
    `grace` (the seconds a run may take to start) are declared, and nothing reads them."""

    event: str
    dag: str
    on: str
    resolves: str
    grace: int = 300


def refuse_unlisted(machine: str, writers: Mapping[str, tuple[Writer, ...]], listed: Collection[str]) -> None:
    """Refuse a machine whose writers name a workflow (`<instance>/<workflow>`) that `listed` lacks, by name.

    A `<instance>/*` entry of `listed` stands for an instance whose workflows are read live and may be read short:
    its missing workflows are warned about, not refused.
    """
    named = {w.actor for ws in writers.values() for w in ws if "/" in w.actor}
    missing = sorted(named - set(listed))
    unread = [name for name in missing if f"{name.split('/')[0]}/*" in listed]
    if unread:
        _LOG.warning("%s: writers name workflows the adapter did not list: %s", machine, unread)
    if refused := [name for name in missing if name not in unread]:
        raise MachineDefinitionError(f"{machine}: writers name workflows no configured adapter lists: {refused}")


@dataclass(frozen=True)
class Compiled:
    """A compiled machine, the adapter events that move it (`adapter event -> machine event`) and who fires each event."""

    name: str
    machine: type[Machine]
    bindings: Mapping[str, str]
    writers: Mapping[str, tuple[Writer, ...]]
    cues: tuple[Cue, ...] = ()
    drawing: Mapping[str, Any] = field(default_factory=dict)
    waits: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    roles: Mapping[str, str | None] = field(default_factory=dict)
    hidden: frozenset[str] = frozenset()
    """The states that declare `hidden`: no lane, count or scheduler sees a task in one."""
    labels: Mapping[str, str] = field(default_factory=dict)
    aliases: Mapping[str, str] = field(default_factory=dict)
    """Each retired name a state declares in `aliases`, by the state id it became."""
    priorities: Mapping[str, int] = field(default_factory=dict)
    """Each state's `priority`, zero when it declares none: the higher state wins a task its dependencies split."""
    policy: Mapping[str, Any] = field(default_factory=dict)
    """The machine's `policy`: who may do what to a task beyond its events' writers."""
    sles: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    """The `sle` of each state that declares one."""


def writers_of(machine: type[Machine]) -> Mapping[str, tuple[Writer, ...]]:
    """The writers a compiled machine declares per event, `{}` for a machine written in Python."""
    return getattr(machine, "writers", {})


def role_of(compiled: Compiled, state: str) -> str | None:
    """The role `state` plays in the machine: `initial` from its flag, else the `role:` it declares, else `final` from its flag, else `None`.

    Raises `KeyError` for a state the machine lacks."""
    return compiled.roles[state]


def compile_document(document: dict[str, Any], path: Path) -> Compiled:
    """Compile a machine `document`; `path` names it in errors."""
    answer = json.loads(compiled(json.dumps(document)))
    if "error" in answer:
        raise MachineDefinitionError(f"{path}: {answer['error']}", path)
    tables = answer["tables"]
    states = _states(tables["states"])
    writers = {
        event: tuple(Writer(**writer) for writer in tables["writers"][event]) for event in document.get("writers", {})
    }
    machine = machine_class(tables["name"], states)
    machine.writers = writers
    machine.citations = _citations(document["events"])
    machine.source = tables["source"]
    machine.unstepped = tuple(tables["unstepped"])
    roles = {state["id"]: state["role"] for state in tables["states"]}
    machine.roles = roles
    machine.outcomes = {name: state["outcome"] for name, state in document["states"].items() if "outcome" in state}
    machine.pulls = {name: state["pulls"] for name, state in document["states"].items() if "pulls" in state}
    machine.phase_skills = {name: state["skill"] for name, state in document["states"].items() if "skill" in state}
    for name in machine.pulls:
        outcome = machine.outcomes.get(name)
        if not any(name in sources_of(move) for move in document["events"].get(outcome, ())):
            raise MachineDefinitionError(
                f"{tables['name']}: {name} has `pulls`, and its outcome is no event leaving it"
            )
    if machine.phase_skills and document.get("type") != "phase machine":
        raise MachineDefinitionError(
            f"{tables['name']}: 'skill' was unexpected: only a phase machine's state names one"
        )
    machine.hidden = frozenset(tables["hidden"])
    machine.priorities = tables["priorities"]
    return Compiled(
        tables["name"],
        machine,
        tables["bindings"],
        writers,
        tuple(Cue(**cue) for cue in document.get("cues", ())),
        {key: document[key] for key in DRAWING if key in document},
        roles=roles,
        hidden=machine.hidden,
        labels=tables["labels"],
        aliases=tables["aliases"],
        priorities=tables["priorities"],
        policy=tables["policy"],
        sles=tables["sles"],
    )


def _states(tables: list[dict[str, Any]]) -> list[State]:
    """The crate's state tables as states, each holding the transitions that leave it."""
    states = {row["id"]: State(row["id"], initial=row["initial"], final=row["final"]) for row in tables}
    for row in tables:
        source = states[row["id"]]
        source.transitions.extend(
            Transition(source, states[move["to"]], move["event"], move["if"], move["unless"])
            for move in row["transitions"]
        )
    return list(states.values())


def _citations(events: Mapping[str, Any]) -> dict[tuple[str, str, str], Mapping[str, str]]:
    """Each cited transition's `cite`, by `(source, event, target)`."""
    return {
        (source, event, transition["to"]): transition["cite"]
        for event, transitions in events.items()
        for transition in transitions
        if "cite" in transition
        for source in sources_of(transition)
    }


def sources_of(transition: Mapping[str, Any]) -> list[str]:
    return [transition["from"]] if isinstance(transition["from"], str) else transition["from"]


def declared_role(declared: Mapping[str, Any]) -> str | None:
    return (
        "initial" if declared.get("initial") else declared.get("role") or ("final" if declared.get("final") else None)
    )
