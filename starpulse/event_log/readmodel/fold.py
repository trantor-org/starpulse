"""How a Task's Events fold into its read-model row.

The row's keys are the read model's columns: StarPulse's own Task fields, the claim, the archive marker and time, and
the Criteria. `version` is the stream version folded last.
"""

import copy
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from functools import cache
from typing import Any

from starpulse.contracts.requests.writer import harness_of
from starpulse.contracts.tasks import routing
from starpulse.contracts.tasks.classification import CHECKED, SHAPE, settled, split_profile
from starpulse.contracts.values.spelling import respelled, spelled
from starpulse.contracts.values.state_values import Role
from starpulse.event_log.schema.stamps import utc
from starpulse.event_log.store import StoredEvent
from starpulse.event_log.store.event_store import UUID
from starpulse.event_log.store.state_rows import StateIndex

Row = dict[str, Any]

TEXT_FIELDS = ("title", "type", "state", "milestone", "description", "plan", "notes", "final_summary")
LIST_FIELDS = ("labels", "dependencies", "references", "documentation", "modified_files")
#: The fields held as the value they name, or None while unset: the classification and the routing data, `frozen` among
#: them (`starpulse.contracts.tasks.classification`, `starpulse.contracts.tasks.routing`).
VALUE_FIELDS = (*SHAPE, "priority", *routing.FIELDS)
OWN_FIELDS = TEXT_FIELDS + LIST_FIELDS
#: The identity and actor fields, each by the record key it is read under.
IDENTITY_KEYS = {
    "dependencyNeeds": "dependency_needs",
    "dependencyKinds": "dependency_kinds",
    "actorMemory": "actor_memory",
    "aliases": "aliases",
    "uuid": "uuid",
}
#: Each of them blank: a text, a list or a map.
IDENTITY_FIELDS: dict[str, Any] = dict.fromkeys(IDENTITY_KEYS.values(), "") | {
    "dependency_needs": [],
    "dependency_kinds": {},
    "actor_memory": {},
    "aliases": [],
}
#: The keys an older Event's `meta` bag held that are fields now, each with its field.
_LEGACY_META = IDENTITY_KEYS | routing.ROUTED | {"frozen": "frozen"}
#: The columns a create or an edit sets whole, beside the Task fields.
_COPIED = ("assignee", "start_criteria", "ask", "stuck", "risks", "lens_notes", "criteria", "comments")
_HELD = frozenset((*OWN_FIELDS, *VALUE_FIELDS, *_COPIED, *IDENTITY_FIELDS, "archived"))
#: The keys an older Event's fields hold that no Task field takes: the fold drops them.
_UNFOLDED = ("meta", "members", "checkpoint", "adr_needed", "duplicate_search", "duplicate_resolution")


class UnknownEvent(ValueError):
    """A Task stream holds an Event type the fold has no rule for."""


class BrokenHistory(ValueError):
    """An Event names something the History before it never made."""


class UnheldField(BrokenHistory):
    """An Event sets a Task field this release does not hold: no skipped legacy Event could have made it."""


def _blank(event: StoredEvent) -> Row:
    row: Row = {
        "id": event.subject_id,
        "version": 0,
        "created_on": utc(event.at),
        "entered_on": utc(event.at),
        "updated_on": utc(event.at),
        "updated_by": "",
    }
    row |= dict.fromkeys(TEXT_FIELDS, "")
    row |= {name: [] for name in LIST_FIELDS}
    row |= dict.fromkeys(VALUE_FIELDS)
    row["type"] = settled("type", "")
    row |= copy.deepcopy(IDENTITY_FIELDS)
    row["uuid"] = event.subject_id if UUID.fullmatch(event.subject_id) else ""
    return row | {
        "plan_revisions": 0,
        "state_times": {},
        "completed_on": None,
        "pins": [],
        "lane_request": None,
        "seed": None,
        "state_id": None,
        "previous_id": None,
        "state_key": None,
        "previous_key": None,
        "assignee": "",
        "previous": "",
        "archived": False,
        "archived_on": None,
        "start_criteria": [],
        "ask": None,
        "stuck": None,
        "risks": None,
        "lens_notes": None,
        "criteria": [],
        "comments": [],
    }


def _set(row: Row, values: dict[str, Any]) -> None:
    for name, value in values.items():
        if name not in _HELD:
            raise UnheldField(f"{row['id']}: {name!r} is not a Task field")
        if name == "archived":  # an older import named the flag; the archive time stands for it
            row["archived_on"] = (row["archived_on"] or row["updated_on"]) if value else None
        elif name == "type" or name in CHECKED:
            row[name] = settled(name, value)
        elif name in OWN_FIELDS:
            row[name] = list(value) if name in LIST_FIELDS else str(value)
        elif name == "comments":  # an Event records a comment's time as epoch seconds
            row[name] = [{**comment, "at": utc(comment["at"])} for comment in value]
        else:
            row[name] = copy.deepcopy(value)
    if values.keys() & {"dependencies", "dependency_kinds"}:  # a mark is its dependency's: none outlives or lacks one
        waited = {name.casefold() for name in row["dependencies"]}
        row["dependency_kinds"] = {
            name: mark for name, mark in row["dependency_kinds"].items() if name.casefold() in waited
        }


def _held(values: Mapping[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in values.items() if name in _HELD}


def _upcast(fields: Mapping[str, Any], meta: Mapping[str, Any]) -> dict[str, Any]:
    """`fields` with each field an older Event recorded only as a key of its `meta` bag; the bag itself is gone, and the
    stored Event is as it was written. A key set to None clears its field, and a routing value its field refuses is none. A
    `profile` an older Event set, in its payload or its `meta`, is the `model` and `effort` it names."""
    held, routed = (
        {name: value for name, value in fields.items() if name not in _UNFOLDED},
        routing.held(meta),
    )
    for key, name in _LEGACY_META.items():
        if key in meta and name not in held:
            held[name] = routed[name] if name in routed else meta[key]
            if held[name] is None:
                held[name] = IDENTITY_FIELDS.get(name)
    if "profile" in held:
        held["model"], held["effort"] = split_profile(held.pop("profile"))
    elif meta.get("profile") and "model" not in held and "effort" not in held:
        held["model"], held["effort"] = split_profile(meta["profile"])
    return held


@cache
def _schema(type: str) -> dict[str, Any]:
    from pydantic import TypeAdapter  # noqa: PLC0415 -- a board read never loads pydantic

    from starpulse.contracts.tasks.events import PAYLOADS  # noqa: PLC0415 -- it loads pydantic

    return TypeAdapter(PAYLOADS[type]).json_schema()


def _laned(type: str, payload: Mapping[str, Any], states: StateIndex) -> Mapping[str, Any]:
    """`payload` with each lane it names spelled as the machine declares that name; a name of none is left as it is."""
    lane = states.spelling_of
    fields = payload.get("changes", payload)
    named: dict[str, Any] = {
        key: lane(fields[key]) for key in ("state", "from", "to", "lane") if isinstance(fields.get(key), str)
    }
    if type == "Remapped":
        named["mapping"] = {lane(old): lane(new) for old, new in fields["mapping"].items()}
    if "changes" in payload:
        return {**payload, "changes": {**fields, **named}}
    return {**payload, **named}


def _known(event: StoredEvent, *, strict: bool) -> StoredEvent:
    """`event` as this release folds it: with the fields an older Event kept in `meta` and, unless `strict`, without the
    Task fields it does not hold (a newer release's, written while this one still serves)."""
    rule, payload = _RULES[event.type], event.payload
    keep = (lambda values: values) if strict else _held
    if rule is _created:
        return replace(event, payload=keep(_upcast(payload, payload.get("meta") or {})))
    if rule is _edited:
        changes = _upcast(payload.get("changes", {}), payload.get("meta") or {})
        return replace(event, payload={**payload, "changes": keep(changes)})
    return event


def _created(row: Row, event: StoredEvent) -> None:
    _set(row, dict(event.payload))
    row["created_by"] = row["created_by"] or event.by or None


def _edited(row: Row, event: StoredEvent) -> None:
    payload = event.payload
    _set(row, dict(payload.get("changes", {})))


def _keyed(row: Row, event: StoredEvent) -> None:
    row["id"] = event.payload["key"]


def _criterion_added(row: Row, event: StoredEvent) -> None:
    kind = event.payload["kind"]
    number = 1 + sum(1 for criterion in row["criteria"] if criterion["kind"] == kind)
    row["criteria"].append({"kind": kind, "n": number, "text": event.payload["text"], "checked": False, "evidence": ""})
    row["criteria"].sort(key=lambda criterion: (criterion["kind"], criterion["n"]))


def _criterion_checked(row: Row, event: StoredEvent) -> None:
    payload = event.payload
    for criterion in row["criteria"]:
        if (criterion["kind"], criterion["n"]) == (payload["kind"], payload["n"]):
            criterion |= {"checked": payload["checked"], "evidence": payload.get("evidence", "")}
            return
    raise BrokenHistory(f"{row['id']}: no {payload['kind']} criterion {payload['n']}")


def _remapped(row: Row, event: StoredEvent) -> None:
    mapping: Any = event.payload["mapping"]
    row["state"] = mapping.get(spelled(row["state"], mapping), row["state"])


def note(event: StoredEvent) -> dict[str, Any]:
    """The comment a `CommentAdded` adds."""
    kept = {"park_note": True} if event.payload.get("parkNote") else {}
    said = {"at": utc(event.at), "actor": event.actor, "text": event.payload["text"], "harness": harness_of(event.by)}
    return said | kept


def _comment(row: Row, event: StoredEvent) -> None:
    row["comments"].append(note(event))


def _claimed(row: Row, event: StoredEvent) -> None:
    assignee = event.payload["assignee"]
    row["assignee"] = assignee
    if all(pin["session"] != assignee for pin in row["pins"]):
        row["pins"] = [*row["pins"], {"session": assignee, "pinned_at": event.at}]


def _plan_revised(row: Row, event: StoredEvent) -> None:
    row["plan_revisions"] += 1


def _lane_requested(row: Row, event: StoredEvent) -> None:
    row["lane_request"] = {**event.payload, "version": event.version, "at": event.at}


def _lane_request_settled(row: Row, event: StoredEvent) -> None:
    if row["lane_request"] and row["lane_request"]["version"] == event.payload["request"]:
        row["lane_request"] = None


def _seed_reopened(row: Row, event: StoredEvent) -> None:
    row["seed"] = {**event.payload, "cleared": None}


def _seed_cleared(row: Row, event: StoredEvent) -> None:
    """Mark the seed reopen cleared when the Event names its red seed; a clear of an older red seed leaves it as it was."""
    held, payload = row["seed"], event.payload
    if held and held["commit"] == payload["red"]:
        row["seed"] = {**held, "cleared": {"commit": payload["commit"], "pipeline": payload["pipeline"]}}


def _released(row: Row, event: StoredEvent) -> None:
    row["assignee"] = ""


def _moved(row: Row, event: StoredEvent) -> None:
    """Enter the lane `event` names at its time; a move into the lane the Task holds leaves `previous`, the lane before
    the last change, and `entered_on`, when the Task entered its lane, as they were."""
    lane = event.payload["to"]
    if lane != row["state"]:
        row.update(previous=row["state"], state=lane, entered_on=utc(event.at))


def _freeze(row: Row, frozen: dict[str, Any] | None) -> None:
    row["frozen"] = frozen


def _frozen(row: Row, event: StoredEvent) -> None:
    _freeze(row, dict(event.payload))


def _nothing(row: Row, event: StoredEvent) -> None:
    """An Event that records an attempt and changes no column."""


_RULES: dict[str, Callable[[Row, StoredEvent], None]] = {
    "TaskCreated": _created,
    "TaskImported": _created,
    "FieldsEdited": _edited,
    "TaskKeyed": _keyed,
    "CriterionAdded": _criterion_added,
    "CriterionChecked": _criterion_checked,
    "CommentAdded": _comment,
    "Claimed": _claimed,
    "Released": _released,
    "ClaimRefused": _nothing,
    "PlanRevised": _plan_revised,
    "LaneRequested": _lane_requested,
    "LaneRequestSettled": _lane_request_settled,
    "SeedReopened": _seed_reopened,
    "SeedCleared": _seed_cleared,
    "TaskFrozen": _frozen,
    "TaskUnfrozen": lambda row, _: _freeze(row, None),
    "Transitioned": _moved,
    "Remapped": _remapped,
    "Archived": lambda row, event: row.update(archived_on=utc(event.at)),
    "Rehydrated": lambda row, event: row.update(archived_on=None),
    "Migrated": _nothing,  # a stored History holds these, and the migration that restores criteria replays it
}


def _archive_state(row: Row, event: StoredEvent, states: StateIndex) -> bool:
    """A Task's state alone says it is archived: an archived Task outside Done enters the final state, keeping its lane as
    `previous`, and a `Rehydrated` Task there returns to that lane. An `Archived` of a Done Task leaves its state."""
    state = states.resolve(None, row["state"])
    role = states.role_of(state)
    if event.type == "Rehydrated" and role == Role.FINAL and row["previous"]:
        row.update(state=row["previous"], previous=row["state"], entered_on=utc(event.at))
    elif (
        event.type != "Rehydrated"
        and row["archived_on"] is not None
        and role != Role.FINAL
        and not states.done(state)
        and (final := states.final_label())
    ):
        row.update(previous=row["state"], state=final, entered_on=utc(event.at))
    else:
        return False
    return True


def _close_stay(row: Row, state: str, seconds: float) -> None:
    held = row["state_times"].get(state, {"seconds": 0.0, "stays": 0})
    total = {"seconds": round(held["seconds"] + seconds, 6), "stays": held["stays"] + 1}
    row["state_times"] = row["state_times"] | {state: total}


def apply(row: Row | None, event: StoredEvent, *, strict: bool = True, states: StateIndex | None = None) -> Row:
    """`row` after `event`, changed in place; `row` is None before a Task's first Event.

    With `states`, a row whose lane an Event changed takes the id of that state: a `Transitioned` Event's `state_key` names
    it, else the label the row holds is resolved through the legacy mapping, and a lane the machine lacks gets a state row of
    its own with no role.
    Without, `state_id` stays as it was.

    Not `strict`, a Task field this release does not hold is passed over rather than refused, so a worker a reload is
    replacing serves the History its replacement's release writes. A fold whose row the read model persists stays strict:
    a row persisted without the field would never fold it again."""
    rule = _RULES.get(event.type)
    if rule is None:
        raise UnknownEvent(f"{event.subject_id}: no fold rule for {event.type}")
    row = _blank(event) if row is None else row
    lane, held, was, entered = row["state"], row["state_id"], row["previous"], row["entered_on"]
    known = _known(event, strict=strict)
    payload = respelled(_schema(event.type), known.payload)
    if states is not None:
        payload = _laned(event.type, payload, states)
    event = replace(known, payload=payload)
    rule(row, event)
    shifted = states is not None and _archive_state(row, event, states)
    if states is not None and row["state"] != lane:
        key = None if shifted else event.payload.get("state_key")
        row["state_id"] = states.resolve(key if isinstance(key, str) else None, row["state"])
        row["state_key"] = states.key_of_id(row["state_id"])
        left = states.key_of_id(held)
        if left and row["state_id"] != held and event.type != "Remapped":  # a remap renames a lane, so none is left
            _close_stay(row, left, (utc(event.at) - entered).total_seconds())
        role = states.role_of(row["state_id"])
        if states.done(row["state_id"]):  # the reopen is over, so a later one is no seed's
            row["seed"] = None
        if role != Role.FINAL:
            ended = states.ends(row["state_id"])
            row["completed_on"] = (row["completed_on"] or utc(event.at)) if ended else None
        elif states.role_of(held) != Role.FINAL and not states.done(held):  # only an archive from Done stays complete
            row["completed_on"] = None
        if row["previous"] != was:
            row["previous_id"], row["previous_key"] = held, states.key_of_id(held)
            if states.means(held, Role.ATTENTION) and not states.means(row["state_id"], Role.WAITING):
                # its question is answered or moot; the description and comments keep the record. A park on a board fix
                # keeps it in Waiting (the park edit already cleared any other), for the task actor to ask again
                row["ask"] = row["stuck"] = None
    if states is not None:  # derived like the keys, never stored: the state says a Task is archived
        if states.done(row["state_id"]):  # a finished Task holds no archive time, whatever its History archived
            row["archived_on"] = None
        row["archived"] = states.role_of(row["state_id"]) == Role.FINAL or (
            row["archived_on"] is not None and states.final_label() is None  # no final state: it stays in its lane
        )
    row["version"] = event.version
    row["updated_on"] = utc(event.at)
    row["updated_by"] = event.by
    return row


def lists_comments(event: StoredEvent) -> bool:
    """Whether `event` sets the Task's whole comment list, replacing the comments it held, rather than adding one."""
    rule, payload = _RULES.get(event.type), event.payload
    listed = payload if rule is _created else payload.get("changes", {}) if rule is _edited else {}
    return "comments" in listed


def fold_into(
    batch: Iterable[StoredEvent],
    held: dict[str, tuple[Row | None, int]],
    load: Callable[[str], tuple[Row | None, int]],
    states: StateIndex | None = None,
) -> set[str]:
    """Fold each Event onto its Task's row in `held`, loading a row it lacks; the Tasks an Event folded in set the whole
    comment list of, whose comments replace the stored ones. A row remembers the position it last folded (`seq`): an
    Event at or before it was folded already, so folding it again adds nothing."""
    listed: set[str] = set()
    for event in batch:
        task = event.subject_id
        if task not in held:
            held[task] = load(task)
        row, seq = held[task]
        if event.position <= seq:
            continue
        folded = apply(row, event, states=states)
        held[task] = (folded, event.position)
        if lists_comments(event):
            listed.add(task)
    return listed


def fold(row: Row | None, event: StoredEvent) -> Row:
    """`row` after `event`, as a new row; `row` is None before a Task's first Event."""
    return apply(copy.deepcopy(row), event)


def replay(events: Iterable[StoredEvent], *, strict: bool = True, states: StateIndex | None = None) -> Row:
    """The row some Events fold into; empty for no Events. `strict` and `states` as `apply` takes them."""
    row: Row | None = None
    for event in events:
        row = apply(row, event, strict=strict, states=states)
    return row or {}
