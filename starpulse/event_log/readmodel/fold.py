"""How a Task's Events fold into its read-model row.

The row's keys are the read model's columns: StarPulse's own Task fields, the claim, the archive marker and time, and
the Criteria. `version` is the stream version folded last.
"""

import copy
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from typing import Any

from starpulse.contracts import routing
from starpulse.contracts.classification import ALLOWED, CHECKED, settled, split_profile
from starpulse.event_log.store import StoredEvent
from starpulse.event_log.store.event_store import MIGRATED, MIGRATION, UUID
from starpulse.event_log.store.state_rows import StateIndex

Row = dict[str, Any]

TEXT_FIELDS = ("title", "type", "state", "milestone", "description", "plan", "notes", "final_summary")
LIST_FIELDS = ("labels", "dependencies", "references", "documentation", "modified_files")
#: The fields held as the value they name, or None while unset: the classification and the routing data, `frozen` among
#: them (`starpulse.contracts.classification`, `starpulse.contracts.routing`).
VALUE_FIELDS = (*ALLOWED, "priority", *routing.FIELDS)
OWN_FIELDS = TEXT_FIELDS + LIST_FIELDS
#: The identity and actor fields, each by the record key it is read under.
IDENTITY_KEYS = {
    "adrNeeded": "adr_needed",
    "duplicateSearch": "duplicate_search",
    "duplicateResolution": "duplicate_resolution",
    "dependencyNeeds": "dependency_needs",
    "actorMemory": "actor_memory",
    "members": "members",
    "aliases": "aliases",
    "uuid": "uuid",
}
#: Each of them blank: a text, a list or a map.
IDENTITY_FIELDS: dict[str, Any] = dict.fromkeys(IDENTITY_KEYS.values(), "") | {
    "dependency_needs": [],
    "actor_memory": {},
    "members": {},
    "aliases": [],
}
#: The keys an older Event's `meta` bag held that are fields now, each with its field.
_LEGACY_META = IDENTITY_KEYS | routing.ROUTED | {"frozen": "frozen"}
#: The columns a create or an edit sets whole, beside the Task fields.
_COPIED = ("assignee", "archived", "start_criteria", "ask", "criteria", "comments")
_HELD = frozenset((*OWN_FIELDS, *VALUE_FIELDS, *_COPIED, *IDENTITY_FIELDS))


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
        "created_at": event.at,
        "entered_at": event.at,
        "updated_at": event.at,
    }
    row |= dict.fromkeys(TEXT_FIELDS, "")
    row |= {name: [] for name in LIST_FIELDS}
    row |= dict.fromkeys(VALUE_FIELDS)
    row["type"] = settled("type", "")
    row |= copy.deepcopy(IDENTITY_FIELDS)
    row["uuid"] = event.subject_id if UUID.fullmatch(event.subject_id) else ""
    return row | {
        "state_id": None,
        "previous_id": None,
        "state_key": None,
        "previous_key": None,
        "assignee": "",
        "legacy": "",
        "previous": "",
        "released": None,
        "archived": False,
        "archived_at": None,
        "start_criteria": [],
        "ask": None,
        "criteria": [],
        "comments": [],
    }


def _set(row: Row, values: dict[str, Any]) -> None:
    for name, value in values.items():
        if name not in _HELD:
            raise UnheldField(f"{row['id']}: {name!r} is not a Task field")
        if name in CHECKED:
            row[name] = settled(name, value)
        elif name in OWN_FIELDS:
            row[name] = list(value) if name in LIST_FIELDS else str(value)
        else:
            row[name] = copy.deepcopy(value)


def _held(values: Mapping[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in values.items() if name in _HELD}


def _upcast(fields: Mapping[str, Any], meta: Mapping[str, Any]) -> dict[str, Any]:
    """`fields` with each field an older Event recorded only as a key of its `meta` bag; the bag itself is gone, and the
    stored Event is as it was written. A key set to None clears its field, and a routing value its field refuses is none. A
    `profile` an older Event set, in its payload or its `meta`, is the `model` and `effort` it names."""
    held, routed = {name: value for name, value in fields.items() if name != "meta"}, routing.held(meta)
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
    row["state"] = event.payload["mapping"].get(row["state"], row["state"])


def _comment(row: Row, event: StoredEvent) -> None:
    row["comments"].append({"at": event.at, "actor": event.actor, "text": event.payload["text"]})


def _claimed(row: Row, event: StoredEvent) -> None:
    row.update(assignee=event.payload["assignee"], released=None)


#: The actor of a release the task actor makes: an idle holder's claim, ended in place so a session is started on the task.
IDLE_RELEASER = "starpulse/task-actor"


def _released(row: Row, event: StoredEvent) -> None:
    payload = event.payload
    row["assignee"] = ""
    row["released"] = None
    if "ttl" in payload:
        row["released"] = {
            "at": event.at,
            "session": payload["session"],
            "last_renewal": payload["last_renewal"],
            "ttl": payload["ttl"],
        }
    elif event.actor == IDLE_RELEASER:
        row["released"] = {"at": event.at, "session": "", "last_renewal": event.at, "ttl": 0, "idle": True}


def _moved(row: Row, event: StoredEvent) -> None:
    """Enter the lane `event` names at its time; a move into the lane the Task holds leaves `previous`, the lane before
    the last change, and `entered_at`, when the Task entered its lane, as they were."""
    lane = event.payload["to"]
    if lane != row["state"]:
        row.update(previous=row["state"], state=lane, entered_at=event.at)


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
    "PlanRevised": _nothing,
    "LaneRequested": _nothing,
    "LaneRequestSettled": _nothing,
    "TaskFrozen": _frozen,
    "TaskUnfrozen": lambda row, _: _freeze(row, None),
    "Transitioned": _moved,
    "Remapped": _remapped,
    "Archived": lambda row, event: row.update(archived=True, archived_at=event.at),
    "Rehydrated": lambda row, event: row.update(archived=False, archived_at=None),
    MIGRATED: _nothing,
}


def apply(row: Row | None, event: StoredEvent, *, strict: bool = True, states: StateIndex | None = None) -> Row:
    """`row` after `event`, changed in place; `row` is None before a Task's first Event.

    With `states`, a row whose lane an Event changed takes the id of that state: a `Transitioned` Event's `state_key` names
    it, else the label the row holds is resolved through the legacy mapping, and a lane the machine lacks leaves it None.
    Without, `state_id` stays as it was.

    Not `strict`, a Task field this release does not hold is passed over rather than refused, so a worker a reload is
    replacing serves the History its replacement's release writes. A fold whose row the read model persists stays strict:
    a row persisted without the field would never fold it again.

    On a row a skipped legacy event left legacy, an Event naming history that event held is passed over, so one such
    Event cannot stall a fold; a row with no legacy Event refuses it. A strict fold refuses a Task field this
    release does not hold on a legacy row too, so a batch rolls back rather than persisting a row that dropped it."""
    rule = _RULES.get(event.type)
    if rule is None:
        raise UnknownEvent(f"{event.subject_id}: no fold rule for {event.type}")
    row = _blank(event) if row is None else row
    lane, held, was = row["state"], row["state_id"], row["previous"]
    row["legacy"] = "" if event.type == MIGRATED else event.legacy or row["legacy"]
    if not event.legacy:
        applied = _known(event, strict=strict)
        if row["legacy"]:  # a skipped legacy event may have held what this one refers to
            trial = copy.deepcopy(row)
            try:
                rule(trial, applied)
            except UnheldField:
                raise
            except BrokenHistory:
                pass
            else:
                row.update(trial)
        else:
            rule(row, applied)
    if states is not None and row["state"] != lane:
        key = event.payload.get("state_key")
        row["state_id"] = states.resolve(key if isinstance(key, str) else None, row["state"])
        row["state_key"] = states.key_of_id(row["state_id"])
        if row["previous"] != was:
            row["previous_id"], row["previous_key"] = held, states.key_of_id(held)
            if (
                states.role_of(held) == "attention"
                and row["state_key"] != "waiting"  # lane-rule: waits for a waiting role the machine does not declare
            ):  # its question is answered or moot; the description and comments keep the record. A park on a board fix
                # keeps it in Waiting (the park edit already cleared any other), for the task actor to ask again
                row["ask"] = None
    row["version"] = event.version
    if event.writer != MIGRATION:  # a migration rewrites how a Task is held, not the Task
        row["updated_at"] = event.at
    return row


def lists_comments(event: StoredEvent) -> bool:
    """Whether `event` sets the Task's whole comment list, replacing the comments it held, rather than adding one."""
    rule, payload = _RULES.get(event.type), event.payload
    listed = payload if rule is _created else payload.get("changes", {}) if rule is _edited else {}
    return not event.legacy and "comments" in listed


def fold_into(
    batch: Iterable[StoredEvent],
    held: dict[str, tuple[Row | None, int]],
    load: Callable[[str], tuple[Row | None, int]],
    keys: Mapping[str, str] = {},
    states: StateIndex | None = None,
) -> set[str]:
    """Fold each Event onto its Task's row in `held`, loading a row it lacks; the streams an Event folded in set the
    whole comment list of, whose comments replace the stored ones. A row
    remembers the position it last folded (`seq`): an Event at or before it was folded already, so a second reader
    from a stale checkpoint adds nothing.

    A migrated stream's `TaskKeyed` Event follows its History, so a refold names a new row by the key in `keys`
    from its first Event: the board finds the Task by its key at every point of the refold, not only past that Event.
    A stream whose History stamps its UUID late saved its earlier rows under the key alone, so a row the UUID misses
    is loaded by that key."""
    listed: set[str] = set()
    for event in batch:
        task = event.subject_id
        if task not in held:
            found = load(task)
            held[task] = load(keys[task]) if found[0] is None and task in keys else found
        row, seq = held[task]
        if event.position <= seq:
            continue
        folded = apply(row, event, states=states)
        if row is None and task in keys:
            folded["id"] = keys[task]
        held[task] = (folded, event.position)
        if lists_comments(event):
            listed.add(task)
    return listed


def fold(row: Row | None, event: StoredEvent) -> Row:
    """`row` after `event`, as a new row; `row` is None before a Task's first Event."""
    return apply(copy.deepcopy(row), event)


class _Replayed(Row):
    """A replayed row. Revision 0074 reads its UUID as `meta.uuid`, and a revision on main is never changed: `get`
    answers that one read, and the row holds no such key."""

    def get(self, key: object, default: Any = None, /) -> Any:
        return {"uuid": self["uuid"]} if key == "meta" else super().get(key, default)


def replay(events: Iterable[StoredEvent], *, strict: bool = True, states: StateIndex | None = None) -> Row:
    """The row a Task's whole History folds into; empty for no Events. `strict` and `states` as `apply` takes them."""
    row: Row | None = None
    for event in events:
        row = apply(row, event, strict=strict, states=states)
    return _Replayed(row) if row else {}
