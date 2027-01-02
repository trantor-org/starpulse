"""A machine document in the structured shape the machine routes serve and take, and that shape back as a document.

A document keys its states, events, writers and launches by name; the structured shape lists them, each row with its
`id`, `event` or `name`. A parent's `submachines` hold each link, so a child's `parents` are read off the documents
that link it, and a write keeps only their names.
"""

from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any

from starpulse.contracts.api.dto.machine_definition import MachineDefinition, MachineRecord
from starpulse.contracts.api.dto.pages import MachineRow
from starpulse.contracts.values.state_values import MachineType
from starpulse.event_log.schema.tables import STATE_ONLY_MACHINES

_LINK = ("machine", "state", "exits", "routes", "when", "skill")
_LAYOUT = ("main_line", "tiers", "rests")
_UNSHAPED = ("migrations", "bindings", "cues", "policy", "star_map", "unstepped", "views")

#: The machine every board has, which the others hang off.
BOARD = "board"

Documents = Mapping[str, Mapping[str, Any]]


def _link(link: Mapping[str, Any], machine: str) -> dict[str, Any]:
    return {key: link[key] for key in _LINK if key in link} | {"machine": machine}


def parents_of(name: str, documents: Documents) -> list[dict[str, Any]]:
    """Each link a document of `documents` holds to `name`, naming that parent, then a bare link to each parent `name`
    declares that holds none."""
    declared_name = documents[name].get("name", name) if name in documents else name
    held = [
        _link(link, parent)
        for parent, doc in documents.items()
        for link in doc.get("submachines", ())
        if link["machine"] == declared_name
    ]
    linked = {link["machine"] for link in held}
    declared = documents[name].get("parents", ()) if name in documents else ()
    return held + [{"machine": parent, "state": ""} for parent in declared if parent not in linked]


def held_machines(
    stored: Documents, served: Collection[str], documents: Callable[[], Documents] | None
) -> dict[str, Documents]:
    """Each active machine's name with the documents it is read from: the `stored` ones, and the `served` ones the store
    holds none of, read from `documents`."""
    declared = documents() if documents else {}
    return {name: declared for name in served if name in declared} | dict.fromkeys(stored, stored)


def machine_row(
    name: str, known: Documents, etag: str | None = None, reason: str | None = None, row: str | None = None
) -> MachineRow:
    held = {"etag": etag} if etag else {}  # left unset, a row that holds no etag sends none
    kind, parents = known[name].get("type", MachineType.MACHINE), parents_of(name, known)
    return MachineRow(id=row, name=name, type=kind, parents=parents, archiveReason=reason, **held)


def record(name: str, documents: Documents) -> dict[str, Any]:
    """`name`'s document in the structured shape, its `skill` that of the first parent link naming one."""
    doc = documents[name]
    parents = parents_of(name, documents)
    return {
        "name": name,
        "type": doc.get("type", MachineType.MACHINE),
        "skill": next((link["skill"] for link in parents if link.get("skill")), ""),
        **({"source": doc["source"]} if "source" in doc else {}),
        "states": [{"id": state, **(declared or {})} for state, declared in doc["states"].items()],
        "transitions": _rows(doc["events"], "event"),
        "writers": _rows(doc.get("writers", {}), "event"),
        "launches": [{"name": launch, **declared} for launch, declared in doc.get("launches", {}).items()],
        "parents": parents,
        "children": [_link(link, link["machine"]) for link in doc.get("submachines", ())],
        "layout": {key: doc[key] for key in _LAYOUT if key in doc},
        **({"next": doc["next"]} if doc.get("next") is not None else {}),
        **({"starMap": doc["star_map"]} if "star_map" in doc else {}),
        **({"unstepped": doc["unstepped"]} if "unstepped" in doc else {}),
        **({"stateOnly": True} if name in STATE_ONLY_MACHINES else {}),
    }


def _rows(grouped: Mapping[str, Iterable[Mapping[str, Any]]], key: str) -> list[dict[str, Any]]:
    return [{key: name, **row} for name, rows in grouped.items() for row in rows]


def document(machine: MachineRecord, documents: Documents, replaces: str | None = None) -> dict[str, Any]:
    """The document `machine` writes over the one `documents` holds under `replaces`, which it keeps the `migrations`,
    `bindings`, `cues`, `policy`, `star_map`, `unstepped` and `views` of: the structured shape carries none but
    `star_map` and `unstepped`, which a write ignores when sent. It is validated as a machine file. Raises ValueError for
    a row that names no key or one twice, a `layout` key no machine file holds, a parent link the parent's document does
    not hold, or a document the machine file schema refuses."""
    if extra := machine.layout.keys() - set(_LAYOUT):
        raise ValueError(f"layout holds {', '.join(sorted(extra))}; a machine file lays out only {', '.join(_LAYOUT)}")
    held = parents_of(machine.name, documents)
    for link in machine.parents:
        given = link.model_dump(exclude_unset=True)
        if link.machine in documents and link.state and given not in held:
            raise ValueError(f"{link.machine} holds no link to {machine.name} from {link.state} as written")
    doc: dict[str, Any] = {"name": machine.name, "type": machine.type}
    if machine.source:
        doc["source"] = machine.source
    if parents := list(dict.fromkeys(link.machine for link in machine.parents)):
        doc["parents"] = parents
    doc["states"] = {state: row for state, (row,) in _grouped(machine.states, "id", once=True).items()}
    doc["events"] = _grouped(machine.transitions, "event")
    if machine.writers:
        doc["writers"] = _grouped(machine.writers, "event")
    if machine.children:
        doc["submachines"] = [link.model_dump(exclude_unset=True) for link in machine.children]
    if machine.next is not None:
        doc["next"] = machine.next.model_dump()
    if machine.launches:
        doc["launches"] = {launch: row for launch, (row,) in _grouped(machine.launches, "name", once=True).items()}
    kept = documents.get(replaces or machine.name, {})
    doc |= {key: kept[key] for key in _UNSHAPED if key in kept}
    return MachineDefinition.model_validate(doc | machine.layout).document()


def _grouped(rows: Iterable[Mapping[str, Any]], key: str, *, once: bool = False) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        named = row.get(key)
        if not isinstance(named, str):
            raise ValueError(f"each row names its {key}")  # noqa: TRY004 - a refused body, answered 422
        if once and named in grouped:
            raise ValueError(f"{key} {named} is listed twice")
        grouped.setdefault(named, []).append({k: v for k, v in row.items() if k != key})
    return grouped
