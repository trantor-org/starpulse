"""The named policies: page them, read one, write one whole and archive one. The store's writer judges and makes each
write, so nothing here reads the store ahead of it; each answers the policy's name and raises the `Refusal` of what
will not be done. One thing is judged here: whether what an edit or restore would keep of an earlier version is still
a policy the model reads."""

from collections.abc import Callable, Mapping
from typing import Any

from starpulse.actor.model.derivation import FACTS, FIELDS
from starpulse.actor.model.lane_order import EVENTS
from starpulse.board.adapters.milestone_machine import MILESTONE_MACHINES, TASKLESS
from starpulse.board.model.task_fields import FIELD_NAMES
from starpulse.contracts.api.dto.errors import (
    BindingFilesOnTask,
    BindingNeedsCondition,
    BindingNeedsTask,
    BindingRuleUnloadable,
    BindingsOverlap,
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
from starpulse.contracts.api.dto.policy_definition import ONE_RECORD_SUBJECTS, PolicyDocument
from starpulse.contracts.api.dto.v1_records import PolicyCreateV1, PolicyPatchV1
from starpulse.event_log.machines.machine_store import MachineStore
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.harness.model.harness import SESSION_MACHINES
from starpulse.intake.declaration.catalog import CATALOG
from starpulse.pulls.model.hooks import changes_raised
from starpulse.views.application.commands.guard import PATCH_LOCK, checked
from starpulse.views.application.commands.machines import refuse_overlaps
from starpulse.views.model.machine_shape import Documents

__all__ = ["put_policy"]

#: The refusals the writer answers a policy write with, by code.
_REFUSALS = {
    refusal.model_fields["code"].default: refusal
    for refusal in (
        BindingFilesOnTask,
        BindingNeedsCondition,
        BindingNeedsTask,
        BindingRuleUnloadable,
        BindingsOverlap,
        BindingTwice,
        BindingUnknownEvent,
        BindingUnknownFact,
        BindingUnknownField,
        BindingUnknownKind,
        BindingUnknownMachine,
        BindingUnknownState,
        BindingUnknownType,
        Conflict,
        NotHere,
        PolicyMeaningTaken,
        PolicyNameMismatch,
        PolicyUnknownAdapter,
        PolicyUnknownRole,
        StaleEdit,
    )
}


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


def accepted_machines(known: Documents, forge_machines: Mapping[str, Mapping[str, Any]]) -> Documents:
    """The machines StarPulse accepts events for: the `known` ones beside those it ships, the milestone's, a launch's
    and the `forge_machines`."""
    return {**_declared({**forge_machines, **MILESTONE_MACHINES, **SESSION_MACHINES}), **known}


def _alone_known(
    documents: Callable[[], Documents] | None,
    machines: MachineStore | None,
    forge_machines: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """What this process alone knows of what a policy may name: the machines declared and shipped, the names its code
    holds, and whether it holds a machine store."""
    return {
        "storeless": machines is None,
        "machines": accepted_machines(documents() if documents else {}, forge_machines),
        "adapters": list(CATALOG),
        "facts": list(FACTS),
        "fields": list(changes_raised(FIELD_NAMES)),
        "taskless": list(TASKLESS),
        "one_record": list(ONE_RECORD_SUBJECTS),
        "requests": [key.removeprefix("requests:") for key in FIELDS if key.startswith("requests:")],
        "lane_events": EVENTS,
    }


def _answered(
    registry: PolicyRegistry,
    act: Mapping[str, str | None],
    document: Mapping[str, Any] | None = None,
    *,
    declared: Mapping[str, Any] | None = None,
    report_overlaps: bool = False,
) -> Mapping[str, Any]:
    made = registry.write(act, document, declared=declared, report_overlaps=report_overlaps)
    if refused := made.get("refused"):
        fields = {key: value for key, value in refused.items() if key != "code"}
        raise _REFUSALS[refused["code"]](**fields).refused()
    return made


def _written(
    registry: PolicyRegistry,
    act: Mapping[str, str | None],
    document: Mapping[str, Any] | None = None,
    *,
    declared: Mapping[str, Any] | None = None,
    report_overlaps: bool = False,
) -> str:
    made = _answered(registry, act, document, declared=declared, report_overlaps=report_overlaps)
    if pairs := made.get("overlaps"):
        refuse_overlaps(pairs, report=True)
    return made["name"]


def _rewritten(
    registry: PolicyRegistry,
    act: Mapping[str, str | None],
    given: Mapping[str, Any] | None,
    declared: Mapping[str, Any],
    report_overlaps: bool,
) -> str:
    # an edit or restore keeps fields an earlier version wrote, and only the model tells whether they still make a
    # policy: the writer answers what it would store, writing nothing, then stores what the model read of it
    held = _answered(registry, act, given)
    judged = _stored(_document(held["document"]))
    act = {**act, "judged": held["version"]}
    return _written(registry, act, judged, declared=declared, report_overlaps=report_overlaps)


def put_policy(
    request: PolicyDocument,
    name: str,
    documents: Callable[[], Documents] | None,
    machines: MachineStore | None,
    registry: PolicyRegistry | None,
    forge_machines: Mapping[str, Mapping[str, Any]],
    report_overlaps: bool = False,
) -> str:
    """Make the policy `request` holds the version of `name` that governs, creating the policy where there is none; 422,
    storing nothing, for a body naming another policy or one binding twice, a binding naming a machine, event or state
    key that does not exist, or a write rule the board cannot load."""
    return _written(
        _held(registry),
        {"kind": "put", "name": name},
        _stored(request),
        declared=_alone_known(documents, machines, forge_machines),
        report_overlaps=report_overlaps,
    )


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
    declared = _alone_known(documents, machines, forge_machines)
    with PATCH_LOCK:  # a machine write checks the governing rules before it lands
        return _written(registry, {"kind": "create"}, _stored(made), declared=declared, report_overlaps=report_overlaps)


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
    given = edit.model_dump(exclude_unset=True, exclude={"etag"})
    declared = _alone_known(documents, machines, forge_machines)
    with PATCH_LOCK:
        return _rewritten(registry, {"kind": "edit", "of": ref, "etag": edit.etag}, given, declared, report_overlaps)


def archive_policy(ref: str, registry: PolicyRegistry | None, reason: str | None = None) -> str:
    """Archive the policy `ref` names, keeping every version and `reason`, and answer its name; 404 for one with no
    governing version."""
    registry = _held(registry)
    with PATCH_LOCK:
        return _written(registry, {"kind": "archive", "of": ref, "reason": reason})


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
    declared = _alone_known(documents, machines, forge_machines)
    with PATCH_LOCK:
        return _rewritten(registry, {"kind": "restore", "of": ref}, None, declared, report_overlaps)
