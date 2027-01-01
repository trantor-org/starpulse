"""The owner's kinds and types: read a list, or apply it whole."""

import json
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

import _starpulse_board

from starpulse.contracts.api.dto.errors import ListNameInUse, NoPolicyStore, UndeclaredPhase
from starpulse.contracts.api.dto.policy_definition import Binding
from starpulse.contracts.api.dto.v1.lists import TaskKindListV1, TaskKindListWriteV1, TaskKindV1
from starpulse.contracts.api.dto.v1.records import KeyedItemV1, TaskTypeListV1, TaskTypeListWriteV1
from starpulse.contracts.values.spelling import spelled
from starpulse.event_log.machines.machine_store import MachineStore
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.event_log.store.task_lists import NameInUse, TaskLists
from starpulse.views.application.commands.machines import known_machines
from starpulse.views.model.machine_shape import Documents

#: The phase every path may open with, which has no state on a phase machine: claiming the task ends it.
_OPENING = "start"


def _held(registry: PolicyRegistry | None) -> PolicyRegistry:
    if registry is None:
        raise NoPolicyStore().refused()
    return registry


def _values(binding: Binding, field: str) -> Iterator[tuple[str, Any]]:
    """The `(op, value)` of each clause of `binding`'s condition on the task's `field`."""
    if binding.condition is None:
        return
    for clause in binding.condition.clauses():
        if clause.subject in ("task", "task_before") and clause.field == field:
            yield clause.op, clause.value


def _spelled(binding: Binding, field: str, keys: set[str]) -> set[str]:
    """Each of `keys` a write rule's pattern over `field` spells as a word."""
    if binding.refuse is None:
        return set()
    patterns = [
        value for op, value in _values(binding, field) if op in ("matches", "no_match") and isinstance(value, str)
    ]
    return {key for key in keys if any(re.search(rf"\b{re.escape(key)}\b", pattern) for pattern in patterns)}


def _policy_naming(registry: PolicyRegistry, field: str, dropped: set[str]) -> tuple[str, str] | None:
    """The first governing policy that names one of `dropped` for `field`, with that name."""
    for found in registry.governing():
        for stored in found.document["bindings"]:
            named = set(_starpulse_board.policy_named(json.dumps(stored), field))  # as a policy write reads it
            if held := sorted((named & dropped) | _spelled(Binding.model_validate(stored), field, dropped)):
                return found.document["name"], held[0]
    return None


def _refuse_dropped(registry: PolicyRegistry, field: str, listed: list[dict[str, Any]], keys: set[str]) -> None:
    dropped = {item["key"] for item in listed if not item["retired"]} - keys
    if held := _policy_naming(registry, field, dropped):
        policy, key = held
        raise ListNameInUse(error=f"policy {policy} names the {field} {key}, which the list drops").refused()


def declared_phases(
    documents: Callable[[], Documents] | None, machines: MachineStore | None, phase_machine: str | None
) -> set[str]:
    """The phases a path may name: each state of the board's phase machine, and the opening one."""
    drawn: Mapping[str, Any] = known_machines(documents, machines).get(phase_machine or "", {})
    return {_OPENING, *drawn.get("states", ())}


def read_kinds(
    registry: PolicyRegistry | None,
    budgets: Callable[[str], dict[str, float]],
    profiles: Callable[[str], Mapping[str, Mapping[str, str]]],
) -> TaskKindListV1:
    """The kind list, each kind with its `budgets` and default `profiles`, and its version; 503 where the server keeps no
    store."""
    items, version = _held(registry).lists.kinds()
    kinds = [
        TaskKindV1(**item, timeBudgets=budgets(item["key"]), defaultProfiles=profiles(item["key"])) for item in items
    ]
    return TaskKindListV1(taskKinds=kinds, version=version)


def read_types(registry: PolicyRegistry | None) -> TaskTypeListV1:
    """The type list and its version; 503 where the server keeps no store."""
    stored, version = _held(registry).lists.types()
    types = [KeyedItemV1(**item) for item in stored]
    return TaskTypeListV1(taskTypes=types, version=version)


def _applied(put: Callable[[TaskLists], None], lists: TaskLists) -> None:
    try:
        put(lists)
    except NameInUse as error:
        raise ListNameInUse(error=str(error)).refused() from error


def apply_kinds(
    request: TaskKindListWriteV1,
    documents: Callable[[], Documents] | None,
    machines: MachineStore | None,
    phase_machine: str | None,
    registry: PolicyRegistry | None,
    budgets: Callable[[str], dict[str, float]],
    profiles: Callable[[str], Mapping[str, Mapping[str, str]]],
) -> TaskKindListV1:
    """Make the list `request` holds the kind list and answer it; 422 for a new or changed path naming an undeclared
    phase, and 409 when it drops a kind an open task or a governing policy names."""
    held = _held(registry)
    phases = declared_phases(documents, machines, phase_machine)
    listed = held.lists.kinds()[0]
    stored = {item["key"]: item["path"] for item in listed}
    items = [
        kind.model_copy(update={"path": [spelled(phase, phases) for phase in kind.path]}) for kind in request.taskKinds
    ]
    for kind in items:
        # a path as stored names nothing new, so a board that declares fewer phases can still edit its list
        if kind.path != stored.get(kind.key) and (
            unknown := next((phase for phase in kind.path if phase not in phases), None)
        ):
            raise UndeclaredPhase(kind=kind.key, phase=unknown).refused()
    _refuse_dropped(held, "kind", listed, {kind.key for kind in request.taskKinds})
    _applied(lambda lists: lists.put_kinds([kind.model_dump() for kind in items]), held.lists)
    return read_kinds(held, budgets, profiles)


def apply_types(request: TaskTypeListWriteV1, registry: PolicyRegistry | None) -> TaskTypeListV1:
    """Make the list `request` holds the type list and answer it; 409 when it drops a type an open task or a governing
    policy names."""
    held = _held(registry)
    _refuse_dropped(held, "type", held.lists.types()[0], {item.key for item in request.taskTypes})
    _applied(lambda lists: lists.put_types([item.model_dump() for item in request.taskTypes]), held.lists)
    return read_types(held)
