"""A machine as plain data, and the run of one through events.

A `Machine` subclass carries the `states` a definition declares. An instance sits in one state and takes the first
transition of an event whose `when` group of blocks holds, and `unless` does not, on the facts sent with it; an
event the state cannot take is ignored. The crate in `machine_engine/write_rules` judges the guards and picks the
transition. A taken transition tells the machine's model, when it defines them: `on_transition(event)` and
`on_<EVENT>()`.
"""

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from _starpulse_machines import Runner
from _starpulse_machines import field_matches as holds

__all__ = ["Machine", "State", "Transition", "bars", "block_holds", "fields_read", "machine_class"]


class State:
    """A declared state and the transitions that leave it, in declaration order."""

    def __init__(self, id: str, *, initial: bool = False, final: bool = False) -> None:
        self.id = id
        self.name = id.replace("_", " ").capitalize()
        self.initial = initial
        self.final = final
        self.transitions: list[Transition] = []


@dataclass(frozen=True)
class Transition:
    """One event's move from `source` to `target`, taken when `when` holds and `unless` does not."""

    source: State
    target: State
    event: str
    when: Mapping[str, Any] | None = None
    unless: Mapping[str, Any] | None = None


def block_holds(group: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
    """Whether `group`, a guard's blocks over the subject `event`, holds on `facts`."""
    return holds(json.dumps(group), _wire(fields_read(group), facts))


def bars(unless: Mapping[str, Any] | None, facts: Mapping[str, Any]) -> bool:
    """Whether the clauses of `unless` that read only `facts` hold; at any depth, a `none` group and a clause on another
    fact are left to the board rules."""
    judged = _known(unless or {}, facts)
    return judged is not None and block_holds(judged, facts)


def _known(block: Mapping[str, Any], facts: Mapping[str, Any]) -> Mapping[str, Any] | None:
    if "field" in block:
        return block if block["field"] in facts else None
    groups = {
        group: kept
        for group, blocks in block.items()
        if group != "none" and (kept := [known for each in blocks if (known := _known(each, facts))])
    }
    return groups or None


def fields_read(block: Mapping[str, Any]) -> frozenset[str]:
    """The fields the clauses of `block` read."""
    if "field" in block:
        return frozenset({block["field"]})
    return frozenset(field for items in block.values() for item in items for field in fields_read(item))


def _wire(named: Collection[str], facts: Mapping[str, Any]) -> str:
    """The facts a guard names, as the JSON the crate reads: no other fact can change its verdict."""
    return json.dumps({name: _spelled(facts[name]) for name in named if name in facts})


def _spelled(fact: Any) -> Any:
    """`fact`, or an empty object for one the crate cannot read (NaN, an object, a lone surrogate, too large a number
    or too deep a list): present, and equal to nothing."""
    try:
        holds('{"all": []}', json.dumps({"fact": fact}))
    except TypeError, ValueError:
        return {}
    return fact


class Machine:
    """A machine's declaration as class attributes, and an instance that moves through it.

    `model` holds the extended state a machine's callbacks change; `start_value` is the id of the state it begins in
    when that is not the initial one. `RESTS` names states a procedure ends in though an event leaves them."""

    states: tuple[State, ...] = ()
    states_map: Mapping[str, State] = {}
    runner: Runner
    guarded: frozenset[str] = frozenset()
    RESTS: Collection[str] = ()
    writers: Mapping[str, Any] = {}
    citations: Mapping[tuple[str, str, str], Mapping[str, str]] = {}
    source: str | None = None
    roles: Mapping[str, str | None] = {}
    priorities: Mapping[str, int] = {}
    hidden: frozenset[str] = frozenset()
    outcomes: Mapping[str, str] = {}
    pulls: Mapping[str, str] = {}
    phase_skills: Mapping[str, str] = {}
    unstepped: Collection[str] = ()

    def __init__(self, model: Any = None, start_value: str | None = None) -> None:
        self.model = SimpleNamespace() if model is None else model
        self.current_state_value = start_value or next(state.id for state in self.states if state.initial)

    @property
    def configuration(self) -> frozenset[State]:
        """The state the machine is in, as a set: the shape the paths code reads."""
        return frozenset({self.states_map[self.current_state_value]})

    @property
    def is_terminated(self) -> bool:
        return self.states_map[self.current_state_value].final

    def enabled_events(self, **facts: Any) -> list[str]:
        """The events the current state takes for `facts`, in declaration order."""
        return self.runner.enabled_events(self.current_state_value, _wire(self.guarded, facts))

    def send(self, event: str, **facts: Any) -> None:
        """Take `event`'s first transition that `facts` allow; an event the state cannot take changes nothing."""
        if (target := self.runner.send(self.current_state_value, event, _wire(self.guarded, facts))) is None:
            return
        self.current_state_value = target
        for name, args in (("on_transition", (event,)), (f"on_{event}", ())):
            if callback := getattr(self.model, name, None):
                callback(*args)


def machine_class(name: str, states: Sequence[State]) -> type[Machine]:
    """The `Machine` subclass `name` that declares `states`, with their transitions already in place."""
    moves = [t for state in states for t in state.transitions]
    table = [
        {
            "id": state.id,
            "transitions": [
                {"event": t.event, "to": t.target.id, "if": t.when, "unless": t.unless} for t in state.transitions
            ],
        }
        for state in states
    ]
    declared = {
        "states": tuple(states),
        "states_map": {state.id: state for state in states},
        "runner": Runner(json.dumps(table)),
        "guarded": frozenset(
            field for t in moves for guard in (t.when, t.unless) if guard for field in fields_read(guard)
        ),
    }
    return type(name, (Machine,), declared)
