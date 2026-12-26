"""The owner's kinds and types: read a list, or apply it whole."""

import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from starpulse.contracts.api.dto.errors import ListNameInUse, NoPolicyStore, UndeclaredPhase
from starpulse.contracts.api.dto.policy_definition import Binding, Condition, CreateTaskAction, SetTaskFieldAction
from starpulse.contracts.api.dto.v1_lists import TaskKindListV1, TaskKindListWriteV1, TaskKindV1
from starpulse.contracts.api.dto.v1_records import KeyedItemV1, KeyedListV1, KeyedListWriteV1
from starpulse.event_log.machine_store import MachineStore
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


def _tests(expression: Any) -> Iterator[Mapping[str, Any]]:
    """Each `field` test of a write rule's expression."""
    if isinstance(expression, list):
        for each in expression:
            yield from _tests(each)
    elif isinstance(expression, dict):
        if isinstance(spec := expression.get("field"), dict):
            yield spec
        yield from _tests(list(expression.values()))


def _spelled(binding: Binding, field: str, keys: set[str]) -> set[str]:
    """Each of `keys` a write rule's pattern over `field` spells as a word."""
    patterns = [
        pattern
        for spec in _tests(binding.condition)
        if spec.get("field") == field and isinstance(pattern := spec.get("matches"), str)
    ]
    return {key for key in keys if any(re.search(rf"\b{re.escape(key)}\b", pattern) for pattern in patterns)}


def named(binding: Binding, field: str) -> set[str]:
    """The values of the task field `field` (`kind` or `type`) that `binding` names by text."""
    action, condition, found = binding.action, binding.condition, []
    if isinstance(action, CreateTaskAction):
        found.append(action.task_kind if field == "kind" else action.type)
    elif isinstance(action, SetTaskFieldAction) and action.field == field:
        found.append(action.value)
    if isinstance(condition, Condition):
        for clause in condition.clauses():
            if clause.subject == "task" and clause.field == field:
                found += clause.value if isinstance(clause.value, list) else [clause.value]
    else:
        found += [
            value
            for spec in _tests(condition)
            if spec.get("field") == field and isinstance(values := spec.get("in"), list)
            for value in values
        ]
    return {value for value in found if isinstance(value, str)}


def _policy_naming(registry: PolicyRegistry, field: str, dropped: set[str]) -> tuple[str, str] | None:
    """The first governing policy that names one of `dropped` for `field`, with that name."""
    for found in registry.governing():
        for stored in found.document["bindings"]:
            binding = Binding.model_validate(stored)
            if held := sorted((named(binding, field) & dropped) | _spelled(binding, field, dropped)):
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


def read_kinds(registry: PolicyRegistry | None) -> TaskKindListV1:
    """The kind list and its version; 503 where the server keeps no store."""
    items, version = _held(registry).lists.kinds()
    return TaskKindListV1(items=[TaskKindV1(**item) for item in items], version=version)


def read_types(registry: PolicyRegistry | None) -> KeyedListV1:
    """The type list and its version; 503 where the server keeps no store."""
    items, version = _held(registry).lists.types()
    return KeyedListV1(items=[KeyedItemV1(**item) for item in items], version=version)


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
) -> TaskKindListV1:
    """Make the list `request` holds the kind list and answer it; 422 for a new or changed path naming an undeclared
    phase, and 409 when it drops a kind an open task or a governing policy names."""
    held = _held(registry)
    phases = declared_phases(documents, machines, phase_machine)
    listed = held.lists.kinds()[0]
    stored = {item["key"]: item["path"] for item in listed}
    for kind in request.items:
        # a path as stored names nothing new, so a board that declares fewer phases can still edit its list
        if kind.path != stored.get(kind.key) and (
            unknown := next((phase for phase in kind.path if phase not in phases), None)
        ):
            raise UndeclaredPhase(kind=kind.key, phase=unknown).refused()
    _refuse_dropped(held, "kind", listed, {kind.key for kind in request.items})
    _applied(lambda lists: lists.put_kinds([kind.model_dump() for kind in request.items]), held.lists)
    return read_kinds(held)


def apply_types(request: KeyedListWriteV1, registry: PolicyRegistry | None) -> KeyedListV1:
    """Make the list `request` holds the type list and answer it; 409 when it drops a type an open task or a governing
    policy names."""
    held = _held(registry)
    _refuse_dropped(held, "type", held.lists.types()[0], {item.key for item in request.items})
    _applied(lambda lists: lists.put_types([item.model_dump() for item in request.items]), held.lists)
    return read_types(held)
