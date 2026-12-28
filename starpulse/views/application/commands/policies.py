"""The named policies: page them, read one, write one whole and archive one. Each answers its model and raises the
`Refusal` of what it will not do."""

import json
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from _starpulse_machines import Conditions

from starpulse.actor.model.derivation import FACTS, FIELDS
from starpulse.actor.model.move_rules import untestable
from starpulse.board.adapters.milestone_machine import MILESTONE_MACHINES, TASKLESS
from starpulse.board.model.bindings import policy_of, request_name
from starpulse.board.model.judge import compiled
from starpulse.board.model.task_fields import FIELD_NAMES
from starpulse.contracts.api.dto.errors import (
    BindingFilesOnTask,
    BindingNeedsCondition,
    BindingNeedsTask,
    BindingRuleUnloadable,
    BindingTwice,
    BindingUnknownEvent,
    BindingUnknownFact,
    BindingUnknownField,
    BindingUnknownKind,
    BindingUnknownMachine,
    BindingUnknownState,
    BindingUnknownType,
    Conflict,
    NoPolicyStore,
    NotHere,
    PolicyMeaningTaken,
    PolicyNameMismatch,
    PolicyUnknownAdapter,
    PolicyUnknownRole,
    StaleEdit,
)
from starpulse.contracts.api.dto.policy_definition import (
    AddCriterionAction,
    Binding,
    Condition,
    ConditionHook,
    CreateTaskAction,
    Policy,
    PolicyDocument,
    PolicyRetired,
    PostEventAction,
    RunCommandAction,
    TaskChangeHook,
    TransitionHook,
)
from starpulse.contracts.api.dto.v1_records import PolicyCreateV1, PolicyPatchV1
from starpulse.contracts.values.store_values import PolicyEnd
from starpulse.event_log.machines.machine_store import MachineStore
from starpulse.event_log.store.policy_registry import PolicyRegistry, PolicyVersion, StateRef
from starpulse.event_log.store.state_rows import rows_of
from starpulse.harness.model.harness import SESSION_MACHINES
from starpulse.intake.declaration.catalog import CATALOG
from starpulse.pulls.model.hooks import BOARD, changes_raised
from starpulse.views.application.commands.guard import PATCH_LOCK, checked
from starpulse.views.application.commands.machines import known_machines, refuse_overlaps
from starpulse.views.application.commands.task_lists import named
from starpulse.views.model.machine_shape import Documents
from starpulse.views.model.overlaps import overlaps

__all__ = ["put_policy"]


def _declared(machines: Mapping[str, Mapping[str, Any]]) -> Documents:
    """Described machines in the shape of declared documents."""
    return {
        name: {
            "events": {move["event"]: None for move in drawn["transitions"]},
            "states": {state["id"]: None for state in drawn["states"]},
        }
        for name, drawn in machines.items()
    }


def _held(registry: PolicyRegistry | None) -> PolicyRegistry:
    if registry is None:
        raise NoPolicyStore().refused()
    return registry


def _stored(request: PolicyDocument) -> dict[str, Any]:
    stored = request.model_dump(mode="json", by_alias=True, exclude_unset=True)
    # a null role names no meaning; kept, the board's merge of every policy's roles would let it hide another's
    if roles := stored.get("roles"):
        stored["roles"] = {meaning: key for meaning, key in roles.items() if key is not None}
    return stored


def _policy(found: PolicyVersion, registry: PolicyRegistry) -> Policy:
    return Policy.model_validate(registry.shown(found))


def _listed_keys(bindings: list[Binding], registry: PolicyRegistry) -> None:
    """422 for the first binding naming a kind the owner's list lacks, or filing a type it lacks."""
    kinds, types = (set(registry.lists.keys(field)) for field in ("kind", "type"))
    for binding in bindings:
        if unknown := sorted(named(binding, "kind") - kinds):
            raise BindingUnknownKind(binding=binding.name, kind=unknown[0]).refused()
        action = binding.action
        if isinstance(action, CreateTaskAction) and action.type and action.type not in types:
            raise BindingUnknownType(binding=binding.name, type=action.type).refused()


def _named(binding: Binding) -> Iterator[tuple[str, str | None, dict[PolicyEnd, str]]]:
    """Each machine `binding` names, with the event and the states by hook end it names of it."""
    if isinstance(hook := binding.hook, TransitionHook):
        ends: dict[PolicyEnd, str | None] = {"from": hook.from_, "to": hook.to}
        yield hook.machine, hook.event, {end: state for end, state in ends.items() if state is not None}
    action = binding.action
    if isinstance(action, PostEventAction | AddCriterionAction) and action.machine and action.event:  # no event
        yield action.machine, action.event, {}  # for a criterion the word or a sign-off proves


def _resolved(bindings: list[Binding], known: Documents, machines: MachineStore | None) -> list[StateRef]:
    """The state ids the `bindings` name; 422 for the first machine, event or state key `known` lacks. A machine the
    store holds no rows of, such as one a file declares, has no ids to name."""
    found: list[StateRef] = []
    for binding in bindings:
        for machine, event, states in _named(binding):
            if machine not in known:
                raise BindingUnknownMachine(binding=binding.name, machine=machine).refused()
            declared = known[machine]
            # `writers: {EVENT: []}` declares an event nothing sends, so a rule on it would wait for ever
            if event is not None and (event not in declared["events"] or declared.get("writers", {}).get(event) == []):
                raise BindingUnknownEvent(binding=binding.name, machine=machine, event=event).refused()
            if missing := next((state for state in states.values() if state not in declared["states"]), None):
                raise BindingUnknownState(binding=binding.name, machine=machine, state=missing).refused()
            held = {}
            if machines and states:
                rows = machines.read(lambda db, of=machine: rows_of(db, of))
                held = {row.key: row.id for row in rows}
            found += [StateRef(binding.name, end, held[state]) for end, state in states.items() if state in held]
    return found


def _taskless(bindings: list[Binding]) -> None:
    """422 for the first binding on a machine whose moves name no task that has a condition or an action needing one,
    or a `create_task` on a hook point that names a task."""
    for binding in bindings:
        hook = binding.hook
        if not isinstance(hook, TransitionHook) or hook.machine not in TASKLESS:
            if isinstance(binding.action, CreateTaskAction):
                raise BindingFilesOnTask(binding=binding.name).refused()
            continue
        if binding.condition is not None or not isinstance(binding.action, RunCommandAction | CreateTaskAction):
            raise BindingNeedsTask(binding=binding.name, machine=hook.machine).refused()


def _derived(fact: str) -> bool:
    name = request_name(fact)
    return fact in FACTS or (name != fact and name in FIELDS)


def _recorded(bindings: list[Binding]) -> None:
    """422 for the first binding on a condition fact or a task field's change that nothing records, or a move rule
    testing what none can: it would never run."""
    fields = changes_raised(FIELD_NAMES)
    for binding in bindings:
        hook = binding.hook
        if isinstance(hook, ConditionHook) and hook.fact and not _derived(hook.fact):
            raise BindingUnknownFact(binding=binding.name, fact=hook.fact).refused()
        if (
            isinstance(hook, ConditionHook)
            and not hook.fact
            and isinstance(binding.condition, Condition)
            and (reason := untestable(binding.condition.model_dump(mode="json", by_alias=True, exclude_unset=True)))
        ):
            raise BindingRuleUnloadable(binding=binding.name, reason=reason).refused()
        if isinstance(hook, TaskChangeHook) and hook.field not in fields:
            raise BindingUnknownField(binding=binding.name, field=hook.field).refused()


def _loaded(bindings: list[Binding], stored: list[dict[str, Any]]) -> None:
    """422 for the first write rule the board cannot load from the policy as `stored`, which would stop its next start."""
    refusing = [as_stored for binding, as_stored in zip(bindings, stored, strict=True) if binding.refuse is not None]
    if refusing and all(binding.condition is not None for binding in bindings if binding.refuse is not None):
        try:
            compiled(policy_of(refusing))
            return  # the rules load together: none needs naming
        except ValueError:
            pass  # one or more do not: the loop below names the first
    for binding, as_stored in zip(bindings, stored, strict=True):
        if binding.refuse is None:
            continue
        if binding.condition is None:
            raise BindingNeedsCondition(binding=binding.name).refused()
        try:
            compiled(policy_of([as_stored]))
        except ValueError as error:
            raise BindingRuleUnloadable(binding=binding.name, reason=str(error)).refused() from error


def _compiles(bindings: list[Binding], stored: list[dict[str, Any]]) -> None:
    """422 for the first action binding whose condition the engine cannot compile."""
    conditions = Conditions()
    for binding, as_stored in zip(bindings, stored, strict=True):
        if binding.action is not None and binding.condition is not None:
            try:
                conditions.add(json.dumps(as_stored["condition"]))
            except ValueError as error:
                raise BindingRuleUnloadable(binding=binding.name, reason=str(error)).refused() from error


def accepted_machines(known: Documents, forge_machines: Mapping[str, Mapping[str, Any]]) -> Documents:
    """The machines StarPulse accepts events for: the `known` ones beside those it ships, the milestone's, a launch's
    and the `forge_machines`."""
    return {**_declared({**forge_machines, **MILESTONE_MACHINES, **SESSION_MACHINES}), **known}


def bound(
    request: PolicyDocument,
    known: Documents,
    forge_machines: Mapping[str, Mapping[str, Any]],
    machines: MachineStore | None = None,
    stored: Mapping[str, Any] | None = None,
) -> list[StateRef]:
    """The state ids the bindings of `request` name among the machines `known` draws beside those StarPulse ships
    (the milestone's and the `forge_machines`); 422 for a binding listed twice, naming a machine, event, state key, fact
    or task field nothing declares, holding a write rule the board cannot load, or needing a task on a machine whose
    moves name none. What `put_policy` checks before it stores, so a caller holding the declared machine files can check
    a policy with no server. `stored` is the document `request` dumps to, which a caller that holds it has already
    made."""
    stored = stored or _stored(request)
    names = [binding.name for binding in request.bindings]
    if twice := next((given for given in names if names.count(given) > 1), None):
        raise BindingTwice(binding=twice).refused()
    _loaded(request.bindings, stored["bindings"])
    _compiles(request.bindings, stored["bindings"])
    _taskless(request.bindings)
    _recorded(request.bindings)
    return _resolved(request.bindings, accepted_machines(known, forge_machines), machines)


def _meant_once(request: PolicyDocument, machines: MachineStore | None, registry: PolicyRegistry) -> None:
    """422 for a `roles` naming a role the owner's list does not hold, or a meaning another policy names."""
    named = request.roles.model_dump(exclude_none=True) if request.roles else {}
    if named and machines is not None:
        listed = {role["key"] for role in machines.roles()[0] if not role["retired"]}
        if unknown := next((key for key in named.values() if key not in listed), None):
            raise PolicyUnknownRole(role=unknown).refused()
    for other in registry.governing():
        if other.document["name"] != request.name and (taken := named.keys() & (other.document.get("roles") or {})):
            raise PolicyMeaningTaken(meaning=min(taken), policy=other.document["name"]).refused()


def _refuse_overlapping(stored: Mapping[str, Any], known: Documents, registry: PolicyRegistry, report: bool) -> None:
    """Refuse a rule of the policy `stored` that could move a task at once with another of it or of a governing one."""
    name = stored["name"]
    others = [each.document for each in registry.governing() if each.document["name"] != name]
    found = overlaps([stored, *others], known.get(BOARD))
    refuse_overlaps([pair for pair in found if name in (pair.first.policy, pair.second.policy)], report)


def put_policy(
    request: PolicyDocument,
    name: str,
    documents: Callable[[], Documents] | None,
    machines: MachineStore | None,
    registry: PolicyRegistry | None,
    forge_machines: Mapping[str, Mapping[str, Any]],
    report_overlaps: bool = False,
) -> Policy:
    """Make the policy `request` holds the version of `name` that governs, creating the policy where there is none; 422,
    storing nothing, for a body naming another policy or one binding twice, a binding naming a machine, event or state
    key that does not exist, or a write rule the board cannot load."""
    registry = _held(registry)
    if request.name != name:
        raise PolicyNameMismatch(named=request.name, path=name).refused()
    if unknown := next((each for each in request.requires or [] if each not in CATALOG), None):
        raise PolicyUnknownAdapter(adapter=unknown).refused()
    stored = _stored(request)
    _meant_once(request, machines, registry)
    _listed_keys(request.bindings, registry)
    drawn = {machine for binding in request.bindings for machine, _, _ in _named(binding)}
    known = known_machines(documents, machines, drawn | {BOARD})
    states = bound(request, known, forge_machines, machines, stored)
    _refuse_overlapping(stored, known, registry, report_overlaps)
    found = registry.put(stored, states)
    # the body was validated as a PolicyDocument, so the answer is built from it, not validated again from the dump
    fields = {
        key: getattr(request, key)
        for key in ("name", "on", "requires", "bindings", "roles")
        if key in request.model_fields_set
    }
    missing = {"missing": registry.missing(stored)} if "requires" in stored else {}
    return Policy.model_construct(**fields, **missing, id=found.id, version=found.version)


def _found(ref: str, registry: PolicyRegistry) -> tuple[PolicyVersion, bool]:
    """`registry.find(ref)`; 404 where it names none."""
    if found := registry.find(ref):
        return found
    raise NotHere(noun="policy", ref=ref).refused()


def _document(sent: Mapping[str, Any]) -> PolicyDocument:
    return checked(PolicyDocument, lambda: PolicyDocument.model_validate(sent))


def create_policy(
    request: PolicyCreateV1,
    documents: Callable[[], Documents] | None,
    machines: MachineStore | None,
    registry: PolicyRegistry | None,
    forge_machines: Mapping[str, Mapping[str, Any]],
    report_overlaps: bool = False,
) -> str:
    """Add the policy `request` holds, as `put_policy` stores it, and answer its name; 409 when one of that name
    governs."""
    registry = _held(registry)
    made = _document(request.model_dump(exclude_unset=True))
    with PATCH_LOCK:
        if registry.governing(made.name):
            raise Conflict(error=f"a policy named {made.name} already exists").refused()
        put_policy(made, made.name, documents, machines, registry, forge_machines, report_overlaps)
    return made.name


def edit_policy(
    edit: PolicyPatchV1,
    ref: str,
    documents: Callable[[], Documents] | None,
    machines: MachineStore | None,
    registry: PolicyRegistry | None,
    forge_machines: Mapping[str, Mapping[str, Any]],
    report_overlaps: bool = False,
) -> str:
    """Write the fields `edit` names over the governing version of `ref` and answer the policy's name; 404 for an
    archived one, 409 for an `etag` sent that is not the governing version's."""
    registry = _held(registry)
    with PATCH_LOCK:
        found, archived = _found(ref, registry)
        if archived:
            raise NotHere(noun="policy", ref=ref).refused()
        name = found.document["name"]
        if edit.etag is not None and edit.etag != found.version:
            raise StaleEdit(ident=name, stale=["etag"], current={}).refused()
        given = edit.model_dump(exclude_unset=True, exclude={"etag"})
        put_policy(
            _document({**found.document, **given}), name, documents, machines, registry, forge_machines, report_overlaps
        )
    return name


def archive_policy(ref: str, registry: PolicyRegistry | None, reason: str | None = None) -> str:
    """Archive the policy `ref` names as `delete_policy` does, and answer its name."""
    registry = _held(registry)
    with PATCH_LOCK:
        name = _found(ref, registry)[0].document["name"]
        delete_policy(name, registry, reason)
    return name


def restore_policy(
    ref: str,
    documents: Callable[[], Documents] | None,
    machines: MachineStore | None,
    registry: PolicyRegistry | None,
    forge_machines: Mapping[str, Mapping[str, Any]],
    report_overlaps: bool = False,
) -> str:
    """Make the last version of the archived policy `ref` govern again and answer its name; 409 for one that is not
    archived, 422 for one whose bindings the machines no longer hold."""
    registry = _held(registry)
    with PATCH_LOCK:
        found, archived = _found(ref, registry)
        name = found.document["name"]
        if not archived:
            raise Conflict(error=f"{name} is not archived").refused()
        put_policy(_document(found.document), name, documents, machines, registry, forge_machines, report_overlaps)
    return name


def delete_policy(name: str, registry: PolicyRegistry | None, reason: str | None = None) -> PolicyRetired:
    """Archive the policy `name`, keeping every version and `reason`; 404 for a name with no governing one."""
    if not _held(registry).retire(name, reason):
        raise NotHere(noun="policy", ref=name).refused()
    return PolicyRetired(policy=name)
