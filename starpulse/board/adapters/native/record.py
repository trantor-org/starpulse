"""The native board's Markdown record codec: the text of a task file to the record the board draws, and the record back to text.

Pure text and data, no I/O and no board state: `board` composes it with the History and the guard.
"""

import contextlib
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from functools import cache
from typing import Any

import yaml

from starpulse.board.adapters.native.scan import (
    _CRITERIA,
    _HEADED_DESCRIPTION,
    _ITEM,
    _NOTES,
    _description,
    _split,
    _strings,
    assigned_fields,
)
from starpulse.board.model import start_criteria
from starpulse.board.model.acceptance import (
    ADD_CRITERION,
    appended,
    counts_merge,
    evidence_of,
    proof_of,
    proven,
    resolved,
    signs_off,
    worded,
)
from starpulse.board.model.claims import assignee_of
from starpulse.board.model.writes import OPERATOR
from starpulse.contracts.documents.doc_links import upcast
from starpulse.contracts.tasks import routing
from starpulse.contracts.tasks.classification import ALLOWED, SHAPE, settled
from starpulse.contracts.tasks.tiers import OVERRIDE, derived_tier
from starpulse.machine_engine.model.state_roles import StateRoles

#: The stamps' format, read as UTC.
_STAMP = "%Y-%m-%d %H:%M"
_NOTES_END = re.compile(r"\s*<!-- SECTION:NOTES:END -->")
_PLAN = re.compile(r"<!-- SECTION:PLAN:BEGIN -->(.*?)<!-- SECTION:PLAN:END -->", re.DOTALL)
_DONE = re.compile(r"<!-- DOD:BEGIN -->(.*?)<!-- DOD:END -->", re.DOTALL)
_FINAL_SUMMARY = re.compile(r"<!-- SECTION:FINAL_SUMMARY:BEGIN -->(.*?)<!-- SECTION:FINAL_SUMMARY:END -->", re.DOTALL)
_NEEDS_ATTENTION = re.compile(
    r"<!-- SECTION:NEEDS_ATTENTION:BEGIN -->(.*?)<!-- SECTION:NEEDS_ATTENTION:END -->", re.DOTALL
)
_COMMENTS_BEGIN = "<!-- COMMENTS:BEGIN -->"
_COMMENTS_END = "<!-- COMMENTS:END -->"
_COMMENTS_SECTION = re.compile(f"{_COMMENTS_BEGIN}(.*?){_COMMENTS_END}", re.DOTALL)
_COMMENT_HEAD = re.compile(r"created: (\S+ \S+)\n(?:author: ([^\n]+)\n)?---\n")
_SESSION_LINK = re.compile(r"\*\*Session Link:\*\* (?:local \w+ session `([^`]+)`|(\S+))")
_NOTES_SECTION = "\n## Implementation Notes\n\n<!-- SECTION:NOTES:BEGIN -->\n{}\n<!-- SECTION:NOTES:END -->\n"


#: The front matter key of each Acceptance Criterion's proof, by its number; a word criterion holds none.
_PROOFS = "criterion_proofs"


class _Dumper(getattr(yaml, "CSafeDumper", yaml.SafeDumper)):
    """The safe dumper, which writes a field's named value as the plain string it is."""


#: The C emitter takes an exact `str` alone.
_Dumper.add_multi_representer(StrEnum, lambda dumper, value: dumper.represent_str(str(value)))


class _Spelled(dict[str, str]):
    """Each State key of a board by the status its files spell it as, and the key a status names."""

    def __init__(self, roles: StateRoles, statuses: Iterable[str]) -> None:
        super().__init__({key: status for status in statuses if (key := roles.named_key(status))})
        self.key_of = roles.key_of

    @classmethod
    def verbatim(cls, status: str) -> _Spelled:
        """The spelling of one status as it is."""
        spelled = cls(StateRoles({}, {}), ())
        spelled[status] = status

        def verbatim(label: object) -> str | None:
            return str(label or "").strip() or None

        spelled.key_of = verbatim  # ty: ignore[invalid-assignment]
        return spelled


def _stamped(frontmatter: dict, *, created: bool = False) -> dict:
    """`frontmatter` with `updated_date` (and `created_date` on a new task) set to now in UTC, after the model or status."""
    now = f"{datetime.now(UTC):{_STAMP}}"
    stamps = {key: now for key in ("created_date", "updated_date") if created or key == "updated_date"}
    anchor = next((key for key in ("effort", "assignee") if key in frontmatter), "status")
    stamped: dict[str, Any] = {}
    for key, value in frontmatter.items():
        stamped[key] = stamps.get(key, value)
        if key == anchor:
            stamped |= {stamp: now for stamp in stamps if stamp not in frontmatter}
    return stamped


def _aliases(frontmatter: Mapping[str, Any]) -> list[str]:
    """The ids a task answers to besides its own `id`, as its `aliases` front matter lists them."""
    aliases = frontmatter.get("aliases")
    return [str(alias).strip() for alias in aliases] if isinstance(aliases, list) else []


def _plain(value: Any) -> Any:
    """`value` as a YAML dump and parse hands it back: a tuple is a list; each other value is its own."""
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _section(pattern: re.Pattern[str], body: str) -> str:
    """The text between a section's markers, trimmed; empty when the section is absent."""
    found = pattern.search(body)
    return found.group(1).strip() if found else ""


def _items(pattern: re.Pattern[str], body: str) -> list[dict[str, Any]]:
    """The checklist between a section's markers as `{n, text, checked}`, in file order."""
    found = pattern.search(body)
    return [
        {"n": int(number), "text": text, "checked": mark != " "}
        for mark, number, text in _ITEM.findall(found.group(1) if found else "")
    ]


def _proved(frontmatter: Mapping[str, Any], listed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The `listed` Acceptance Criteria, each with the proof the front matter holds for its number."""
    proofs = frontmatter.get(_PROOFS) or {}
    return [each | proofs.get(str(each["n"]), {}) for each in listed]


def _proofs(criteria: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, str]]:
    """The proof of each of the `criteria` that the agent's word does not prove, and what met it, by its number."""
    return {str(each["n"]): proof | evidence_of(each) for each in criteria if (proof := proof_of(each))}


# `^` under `re.M` and a lazy `.*?` each cost tens of milliseconds over a megabyte of comments; a literal-prefixed pattern
# filtered to line starts is linear and fast.
def _line_starts(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    return (m for m in pattern.finditer(text) if m.start() == 0 or text[m.start() - 1] == "\n")


def _comments(body: str) -> list[dict[str, str]]:
    """The task's comments as `{created, text}`, oldest first, as `_comment` and the Backlog this workspace runs write them."""
    begin = body.find(_COMMENTS_BEGIN)
    end = body.find(_COMMENTS_END, begin + len(_COMMENTS_BEGIN)) if begin >= 0 else -1
    region = body[begin + len(_COMMENTS_BEGIN) : end] if end >= 0 else ""
    heads = list(_line_starts(_COMMENT_HEAD, region))
    ends = [*(head.start() for head in heads[1:]), len(region)]
    return [
        {
            "created": head[1],
            "text": region[head.end() : end].rstrip().removesuffix("---").strip(),
            **({"author": head[2]} if head[2] else {}),
        }
        for head, end in zip(heads, ends, strict=False)
    ]


def _session(notes: str, comments: list[dict[str, Any]]) -> str:
    """The link of the latest `**Session Link:**` line: the newest comment that has one, else the notes', else empty.

    A local-session line names its session UUID, not the word `local` that opens it.
    """
    texts = [notes, *(comment["text"] for comment in comments)]
    links = [m[1] or m[2] for text in texts for m in _line_starts(_SESSION_LINK, text)]
    return links[-1] if links else ""


def _live_criteria(record: dict[str, Any], lane: str, done: str | None, waiting: str | None) -> list[dict[str, Any]]:
    """The record's Start Criteria still in force in `lane`: none once Done, and no wait outside Waiting."""
    if lane == done:
        return []
    if waiting is None or lane == waiting:
        return record["start_criteria"]
    return [each for each in record["start_criteria"] if each["kind"] not in start_criteria.WAITS]


def _record_of(text: str) -> dict[str, Any]:
    """The record of the task file `text`, keyed by the fields the task view draws and edits."""
    return _record_in(*_split(text))


def _record_in(frontmatter: dict, body: str) -> dict[str, Any]:
    description = _description(body)
    notes, comments = _section(_NOTES, body), _comments(body)
    assigned = assigned_fields(frontmatter)
    return {
        "id": str(frontmatter.get("id") or ""),
        "uuid": str(frontmatter.get("uuid") or ""),
        "title": str(frontmatter.get("title") or ""),
        "type": str(frontmatter.get("type") or ""),
        "status": str(frontmatter.get("status") or ""),
        "priority": str(frontmatter.get("priority") or ""),
        "impact": str(frontmatter.get("impact") or ""),
        "urgency": str(frontmatter.get("urgency") or ""),
        "tier": derived_tier(
            _strings(frontmatter.get("labels")), str(frontmatter.get("type") or ""), frontmatter.get("kind")
        ),
        **{field: frontmatter.get(field) for field in SHAPE},
        **assigned,
        "labels": list(_strings(frontmatter.get("labels"))),
        "milestone": str(frontmatter.get("milestone") or ""),
        "source": str(frontmatter.get("source") or ""),
        "follows": str(frontmatter.get("follows") or ""),
        "causedBy": str(frontmatter.get("caused_by") or ""),
        "adrNeeded": str(frontmatter.get("adr_needed") or ""),
        "duplicateSearch": str(frontmatter.get("duplicate_search") or ""),
        "duplicateResolution": str(frontmatter.get("duplicate_resolution") or ""),
        "dependencies": list(_strings(frontmatter.get("dependencies"))),
        "dependencyNeeds": list(_strings(frontmatter.get("dependency_needs"))),
        "dependencyKinds": dict(frontmatter.get("dependency_kinds") or {}),
        "actorMemory": dict(frontmatter.get("actor_memory") or {}),
        "frozen": dict(frontmatter.get("frozen") or {}),
        "references": list(_strings(frontmatter.get("references"))),
        "documentation": list(_strings(frontmatter.get("documentation"))),
        "modifiedFiles": list(_strings(frontmatter.get("modified_files"))),
        "description": description,
        "startCriteria": list(frontmatter.get("start_criteria") or []),
        "start_criteria": start_criteria.authored(frontmatter.get("start_criteria") or []),
        "plan": _section(_PLAN, body),
        "notes": notes,
        "finalSummary": _section(_FINAL_SUMMARY, body),
        "needsAttention": _section(_NEEDS_ATTENTION, body),
        "ask": frontmatter.get("ask") or None,
        "stuck": frontmatter.get("stuck") or None,
        "comments": comments,
        "assignee": assignee_of(frontmatter),
        "session": assignee_of(frontmatter) or _session(notes, comments),
        "createdBy": str(frontmatter.get("created_by") or ""),
        "aliases": _aliases(frontmatter),
        "acceptanceCriteria": _proved(frontmatter, _items(_CRITERIA, body)),
        "definitionOfDone": _items(_DONE, body),
    }


#: The sections an edit rewrites as text: the field's name, the markers' name and the heading a new section gets.
_TEXT_SECTIONS = {
    "description": ("DESCRIPTION", "Description"),
    "plan": ("PLAN", "Implementation Plan"),
    "notes": ("NOTES", "Implementation Notes"),
    "finalSummary": ("FINAL_SUMMARY", "Final Summary"),
    "needsAttention": ("NEEDS_ATTENTION", "Needs attention"),
}
#: The checklists an edit rewrites: the field's name, the markers' name, the heading a new section gets and its pattern.
_CHECKLISTS = {
    "acceptanceCriteria": ("AC", "Acceptance Criteria", _CRITERIA),
    "definitionOfDone": ("DOD", "Definition of Done", _DONE),
}
#: The creation bookkeeping a detail names in camelCase and the task file keeps under a snake_case front matter key.
_FRONT_KEYS = {
    "adrNeeded": "adr_needed",
    "duplicateSearch": "duplicate_search",
    "duplicateResolution": "duplicate_resolution",
    "follows": "follows",
    "causedBy": "caused_by",
}
_SCALARS = {
    "title": "title",
    "assignee": "assignee",
    "type": "type",
    "priority": "priority",
    "impact": "impact",
    "urgency": "urgency",
    "tier": "tier",
    "milestone": "milestone",
    "source": "source",
    **_FRONT_KEYS,
}
_LISTS = {
    "labels": "labels",
    "dependencies": "dependencies",
    "dependencyNeeds": "dependency_needs",
    "references": "references",
    "documentation": "documentation",
    "modifiedFiles": "modified_files",
}
#: The lists whose key a task file leaves out while it holds nothing.
_OPTIONAL_LISTS = {"references", "documentation", "modified_files", "dependency_needs"}
#: The front matter mappings, by the field a writer writes each under.
_MARKS = {"actorMemory": "actor_memory", "dependencyKinds": "dependency_kinds", "criterionProofs": _PROOFS}


def _text(field: str, value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    return value.strip()


def _texts(field: str, value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{field} must be a list of text")
    return value


def _marked(body: str, marker: str, heading: str, inner: str, *, after: str = "") -> str:
    """`body` with the section between `marker`'s comments holding `inner`, which a body without the section gets appended."""
    section = re.compile(rf"(<!-- {marker}:BEGIN -->).*?(<!-- {marker}:END -->)", re.DOTALL)
    if section.search(body):
        return section.sub(lambda found: f"{found[1]}{inner}{found[2]}", body, count=1)
    return body.rstrip("\n") + f"\n\n## {heading}\n{after}<!-- {marker}:BEGIN -->{inner}<!-- {marker}:END -->\n"


def _set_text(body: str, field: str, value: Any) -> str:
    name, heading = _TEXT_SECTIONS[field]
    text = _text(field, value)
    if field == "needsAttention" and not text:  # a heading over empty markers still reads as a section
        return (
            re.sub(
                rf"\n*^## {heading}[ \t]*\n\s*<!-- SECTION:{name}:BEGIN -->.*?<!-- SECTION:{name}:END -->[ \t]*\n?",
                "\n",
                body,
                flags=re.MULTILINE | re.DOTALL,
            ).rstrip("\n")
            + "\n"
        )
    if field == "description" and not re.search(r"<!-- SECTION:DESCRIPTION:BEGIN -->", body):
        if headed := _HEADED_DESCRIPTION.search(body):  # a description under its heading, with no markers
            marked = f"\n<!-- SECTION:DESCRIPTION:BEGIN -->\n{text}\n<!-- SECTION:DESCRIPTION:END -->\n\n"
            return body[: headed.start(1)] + marked + body[headed.end(1) :]
    return _marked(body, f"SECTION:{name}", heading, f"\n{text}\n", after="\n")


def _checklist(field: str, value: Any) -> list[dict[str, Any]]:
    """`value` as a checklist's items, or raise."""
    if not isinstance(value, list) or not all(
        isinstance(item, dict)
        and isinstance(item.get("text"), str)
        and item["text"].strip()
        and isinstance(item.get("checked"), bool)
        for item in value
    ):
        raise ValueError(f"{field} must be a list of items, each with text and checked")
    _one_line_each(field, [item["text"] for item in value])
    return value


def _one_line_each(field: str, texts: Sequence[str]) -> None:
    """Raise for a checklist text of two lines or more: the body keeps one line an item, so the rest would be lost."""
    if any(len(text.strip().splitlines()) > 1 for text in texts):
        raise ValueError(f"each {field} item is one line")


def _set_checklist(task: str, frontmatter: dict, body: str, field: str, value: Any) -> str:
    """`body` with the checklist `field` set to `value`: an entry with a number keeps it and one without takes the next
    after the highest number given, so a list given without numbers is numbered from 1."""
    marker, heading, pattern = _CHECKLISTS[field]
    value = _checklist(field, value)
    held = _proved(frontmatter, _items(pattern, body))
    known = {item["n"] for item in held}
    if unknown := [item["n"] for item in value if "n" in item and item["n"] not in known]:
        numbers = ", ".join(str(item["n"]) for item in held) or "none"
        raise ValueError(f"{task} has no {heading} item #{unknown[0]}: it has {numbers}")
    following = max((item["n"] for item in value if "n" in item), default=0)
    listed = []
    for item in proven(held, value) if field == "acceptanceCriteria" else value:
        if "n" not in item:
            following += 1
        listed.append(item | {"n": item.get("n", following)})
    if field != "acceptanceCriteria" and any(proof_of(item) for item in value):
        raise ValueError("only an Acceptance Criterion names a proof")
    return _listed(frontmatter, body, field, listed)


def _listed(frontmatter: dict, body: str, field: str, listed: list[dict[str, Any]]) -> str:
    """`body` with the numbered checklist `listed` as `field`, the front matter holding each criterion's proof."""
    marker, heading, _ = _CHECKLISTS[field]
    if field == "acceptanceCriteria":
        _set_front(frontmatter, "criterionProofs", _proofs(listed), {})
    lines = [f"- [{'x' if each['checked'] else ' '}] #{each['n']} {str(each['text']).strip()}\n" for each in listed]
    return _marked(body, marker, heading, "\n" + "".join(lines), after="")


def _comment(body: str, text: str, actor: str = OPERATOR) -> str:
    """`body` with `text` appended to its comments by `actor`, as the Backlog this workspace runs writes one."""
    return _appended_comments(body, [(text, actor, "")])


def _appended_comments(body: str, written: Sequence[tuple[str, str, str]]) -> str:
    """`body` with each `(text, actor, created)` appended to its comments in order, the body searched once for all of
    them; a comment with no `created` stamp gets now."""
    now = f"{datetime.now():%Y-%m-%d %H:%M}"
    entry = "".join(
        f"created: {created or now}\nauthor: {actor}\n---\n{text.strip()}\n---\n\n" for text, actor, created in written
    )
    if (end := body.find(_COMMENTS_END)) >= 0:  # a regex with a blank prefix scans a long body position by position
        start = len(body[:end].rstrip(" \t"))
        return body[:start] + entry + body[start:]
    return body.rstrip("\n") + f"\n\n## Comments\n\n<!-- COMMENTS:BEGIN -->\n{entry}<!-- COMMENTS:END -->\n"


def _adding(frontmatter: Mapping[str, Any], body: str, changes: Mapping[str, Any]) -> Mapping[str, Any]:
    """`changes` with the criterion `ADD_CRITERION` names added to those the task holds, as `appended` does, read in this
    write so none written since its caller read the task is dropped."""
    if ADD_CRITERION not in changes:
        return changes
    rest = {key: value for key, value in changes.items() if key != ADD_CRITERION}
    grown = appended(_proved(frontmatter, _items(_CRITERIA, body)), changes[ADD_CRITERION])
    return rest if grown is None else {**rest, "acceptanceCriteria": grown}


def _append_notes(body: str, text: str) -> str:
    """`body` with `text` on a new line at the end of its notes, which a body without notes gets as its first."""
    if _NOTES_END.search(body):
        return _NOTES_END.sub(lambda end: f"\n{text}{end.group()}", body, count=1)
    return body.rstrip("\n") + "\n" + _NOTES_SECTION.format(text)


def _tier(text: str) -> str:
    """`text` as the override a task stores (blank stays blank, which clears it), or raise."""
    tier = text.strip().lower()
    if tier not in ("", OVERRIDE):
        raise ValueError(f"tier must be {OVERRIDE} or blank, not {text!r}")
    return tier


def _dump(frontmatter: Mapping[str, Any]) -> str:
    """`frontmatter` as the YAML a task file holds, in its keys' order, by libyaml when it is built: a third of the time."""
    return yaml.dump(frontmatter, Dumper=_Dumper, sort_keys=False, allow_unicode=True)


@cache
def _start_criteria() -> Any:
    """The validator of a task's start criteria, built once: building it costs milliseconds a write cannot spare."""
    from pydantic import TypeAdapter  # noqa: PLC0415 -- loading a native board loads no pydantic

    from starpulse.contracts.tasks.events import StartCriteria  # noqa: PLC0415

    return TypeAdapter(StartCriteria)


def _set_front(frontmatter: dict, field: str, value: Any, spelled: Mapping[str, str]) -> bool:
    """Set `field` in `frontmatter` and say so, or say it is no front matter field, leaving `frontmatter` as it was."""
    if field in _SCALARS:
        key = _SCALARS[field]
        text = _text(field, value)
        if not text and field == "title":
            raise ValueError("title cannot be empty")
        if field == "tier":
            text = _tier(text)
        frontmatter[key] = text
        if not text:
            del frontmatter[key]
    elif field in SHAPE:
        if value in (None, ""):
            frontmatter.pop(field, None)
        elif field not in ALLOWED or value in ALLOWED[field]:  # the board's rules hold a kind to the owner's list
            frontmatter[field] = value
        else:
            raise ValueError(f"{field} must be one of {', '.join(map(str, ALLOWED[field]))}, not {value!r}")
    elif field == "status":
        if (spelled.key_of(_text(field, value)) or "") not in spelled:
            raise ValueError(f"{value!r} is not a status of this board: {', '.join(spelled.values())}")
        frontmatter["status"] = spelled[spelled.key_of(_text(field, value)) or ""]
    elif field == "incidentParks":  # marks the links an incident's park adds, each owner with its incident's source
        marks = {owner: {"kind": "incident", "source": source} for owner, source in value.items()}
        frontmatter["dependency_kinds"] = {**(frontmatter.get("dependency_kinds") or {}), **marks}
    elif field in _MARKS:
        if not isinstance(value, dict):
            raise ValueError(f"{field} must be a mapping")
        frontmatter[_MARKS[field]] = value
        if not value:
            del frontmatter[_MARKS[field]]
    elif field in ("ask", "stuck"):
        if value:
            frontmatter[field] = _checked_ask(value) if field == "ask" else _checked_stuck(value)
        else:
            frontmatter.pop(field, None)
    elif field == "startCriteria":
        frontmatter["start_criteria"] = _start_criteria().validate_python(value)
        if not value:
            del frontmatter["start_criteria"]
    elif field == "frozen":
        if not isinstance(value, dict):
            raise ValueError(f"{field} must be a mapping")
        frozen = {key: str(value.get(key) or "") for key in ("by", "at", "reason")} if value else {}
        frontmatter["frozen"] = frozen
        if not frozen:
            del frontmatter["frozen"]
    elif field in _LISTS:
        _texts(field, value)
        key = _LISTS[field]
        items = [item.strip() for item in value if item.strip()]
        frontmatter[key] = list(dict.fromkeys(items)) if key == "references" else items  # a task cites a reference once
        if not frontmatter[key] and key in _OPTIONAL_LISTS:
            del frontmatter[key]
    else:
        return False
    return True


def _set_body(task: str, frontmatter: dict, body: str, field: str, value: Any) -> str:
    """`body` with the section or checklist `field` set to `value`; `appendNotes` adds to the notes instead."""
    if field == "appendNotes":
        if not _text(field, value):
            raise ValueError("appendNotes cannot be empty")
        return _append_notes(body, value.strip())
    if field in _TEXT_SECTIONS:
        return _set_text(body, field, value)
    if field in _CHECKLISTS:
        return _set_checklist(task, frontmatter, body, field, value)
    raise ValueError(f"{field} is not an editable field")


def _apply(task: str, frontmatter: dict, body: str, changes: Mapping[str, Any], spelled: Mapping[str, str]) -> str:
    """Set each field of `changes` in `frontmatter` or `body`, returning the body; a field it cannot set raises ValueError."""
    for field, value in changes.items():
        if not _set_front(frontmatter, field, value, spelled):
            body = _set_body(task, frontmatter, body, field, value)
    return body


#: The fields a record holds as their text stripped.
_PROSE = ("description", "plan", "notes", "finalSummary")


def _column_values(changes: Mapping[str, Any], spelled: Mapping[str, str]) -> dict[str, Any]:
    """Each of `changes` as the column holding its field takes it, checked as `_apply` checks it, for the Board crate's
    edit to set; a field no edit sets raises ValueError."""
    values: dict[str, Any] = {}
    for field, value in changes.items():
        front: dict = {}
        if field in _SCALARS:
            _set_front(front, field, value, spelled)
            text = front.get(_SCALARS[field], "")
            if field in ("type", "priority"):
                values[field] = settled(field, text)
            elif field in routing.ROUTED:
                values[field] = routing.held({field: text})[routing.ROUTED[field]]
            else:
                values[field] = text
        elif field in SHAPE or field == "frozen":
            _set_front(front, field, value, spelled)
            values[field] = front.get(field)
        elif field in _LISTS:
            _set_front(front, field, value, spelled)
            values[field] = front.get(_LISTS[field], [])
        elif field in _PROSE:
            values[field] = _text(field, value)
        elif field in _CHECKLISTS:
            values[field] = [item | {"text": item["text"].strip()} for item in _checklist(field, value)]
        elif field == "ask":
            values[field] = _checked_ask(value) if value else None
        elif field == "stuck":
            values[field] = _checked_stuck(value) if value else None
        elif field == "startCriteria":
            values[field] = value
        elif field == "status":
            _set_front(front, field, value, spelled)
            values[field] = front[field]
        elif field == "risks":
            values[field] = _checked_risks(value)
        elif field == "lensNotes":
            values[field] = _checked_lens_notes(value)
        elif field in ("actorMemory", "dependencyKinds"):
            _set_front(front, field, value, spelled)
            values[field] = front.get(_MARKS[field], {})
        else:
            raise ValueError(f"{field} is not an editable field")
    return values


def _checked_ask(value: Any) -> Any:
    """`value` as an `OperatorAsk` when it is one, else a ValueError the edit refuses; a falsy one means no ask and stays."""
    from starpulse.contracts.tasks.operator_ask import ASK  # noqa: PLC0415 -- loading a native board loads no pydantic

    return ASK.validate_python(value) if value else value


def _checked_stuck(value: Any) -> Any:
    """`value` as a `StuckMark`, as `_checked_ask` reads an ask."""
    from starpulse.contracts.tasks.operator_ask import STUCK_MARK  # noqa: PLC0415 -- loading a native board loads no pydantic

    return STUCK_MARK.validate_python(value) if value else value


def _checked_risks(value: Any) -> Any:
    """`value` as a list of `Risk`, each holding every item, as `_checked_ask` reads an ask."""
    from starpulse.contracts.tasks.risk import RISKS, UNSAID  # noqa: PLC0415 -- loading a native board loads no pydantic

    return [UNSAID | risk for risk in RISKS.validate_python(value)]


def _checked_lens_notes(value: Any) -> Any:
    """`value` as a list of `LensNote`, as `_checked_ask` reads an ask."""
    from starpulse.contracts.tasks.lens_note import LENS_NOTES  # noqa: PLC0415 -- loading a native board loads no pydantic

    return LENS_NOTES.validate_python(value)


def _pending(row: Mapping[str, Any]) -> Any:
    """The ask `row` puts to the operator, its stuck mark's first."""
    from starpulse.contracts.tasks.operator_ask import pending  # noqa: PLC0415 -- loading a native board loads no pydantic

    return pending(row["ask"], row["stuck"])


def _asked(ask: Any) -> str:
    """The paragraph `ask` renders as, empty for none."""
    from starpulse.contracts.tasks.operator_ask import render  # noqa: PLC0415 -- loading a native board loads no pydantic

    return render(ask) if ask else ""


def _unasked(reason: str) -> Mapping[str, Any]:
    from starpulse.contracts.tasks.operator_ask import unasked  # noqa: PLC0415 -- loading a native board loads no pydantic

    return unasked(reason)


def _minute(at: datetime) -> datetime | None:
    """The local minute a comment made `at` is dated by; none for the epoch, which holds no time."""
    return at.astimezone().replace(second=0, microsecond=0) if at.timestamp() else None


def _stamp_of(at: datetime) -> str:
    """The text a comment made `at` is stamped with; empty for none."""
    # sliced from the ISO form, which costs half of `strftime` on each comment
    return made.isoformat(" ", "minutes")[:16] if (made := _minute(at)) else ""


def listed_comment(stored: Mapping[str, Any]) -> dict[str, Any]:
    """A `stored` comment as a list serves it, dated by the `created` stamp it kept, else by the minute it was made; the
    epoch where neither holds a time. Built from the stored row: going through `comment_record` costs twice as much."""
    at = None
    if created := stored["created"]:
        with contextlib.suppress(ValueError):
            at = datetime.fromisoformat(created).astimezone()  # a kept stamp is in this server's local time
    else:
        at = _minute(stored["at"])
    return {
        "n": stored["n"],
        "at": at or datetime.fromtimestamp(0, UTC),
        "actor": stored["actor"] or "",
        "text": stored["text"],
        "parkNote": bool(stored["park_note"]),
        "harness": stored["harness"],
    }


def comment_record(stored: Mapping[str, Any]) -> dict[str, Any]:
    """The comment a record lists for the `stored` one."""
    return {
        "created": stored.get("created") or _stamp_of(stored["at"]),
        "text": stored["text"],
        **({"author": stored["actor"]} if stored.get("actor") else {}),
        **({"parkNote": True} if stored.get("park_note") else {}),
    }


def _checklists(criteria: Iterable[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The stored `criteria` as a record lists them, by kind (`ac`, `dod`)."""
    return {
        kind: [
            {key: item[key] for key in ("n", "text", "checked")} | proof_of(item) | evidence_of(item)
            for item in criteria
            if item["kind"] == kind
        ]
        for kind in ("ac", "dod")
    }


def _owned_from(row: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of a record that the Task owns but its comments, from a `row` that need hold no other."""
    items = _checklists(row["criteria"])
    return {
        **{name: row.get(name) for name in ("kind", "model", "effort")},
        "impact": row["impact"] or "",
        "urgency": row["urgency"] or "",
        "causedBy": row["caused_by"] or "",
        "risks": row.get("risks"),
        "lensNotes": row.get("lens_notes"),
        "adrNeeded": row["adr_needed"],
        "duplicateSearch": row["duplicate_search"],
        "duplicateResolution": row["duplicate_resolution"],
        "dependencyNeeds": list(row["dependency_needs"]),
        "actorMemory": dict(row["actor_memory"]),
        "seed": row.get("seed"),
        "references": list(row["references"]),
        "documentation": upcast(row["documentation"]),
        "modifiedFiles": list(row["modified_files"]),
        "description": row["description"],
        "plan": row["plan"],
        "notes": row["notes"],
        "finalSummary": row["final_summary"],
        "uuid": row["uuid"],
        "acceptanceCriteria": items["ac"],
        "definitionOfDone": items["dod"],
    }


def _record_from(row: Mapping[str, Any], spelled: Mapping[str, str]) -> dict[str, Any]:
    """The record `_record_of` draws from a task's file, drawn from its History's replayed `row`: a status is spelled as the
    board spells it, and a comment as the Backlog this workspace runs stamps it."""
    comments = [comment_record(item) for item in row["comments"]]
    return {
        "id": row["id"],
        "title": row["title"],
        "type": row["type"],
        "status": spelled.get(row["state_key"] or "", row["state"]),
        "priority": row["priority"] or "",
        "tier": derived_tier(row["labels"], row["type"], row.get("kind")),
        **{field: row.get(field) for field in SHAPE},
        "labels": list(row["labels"]),
        "milestone": row["milestone"],
        "source": row["source"] or "",
        "follows": row["follows"] or "",
        "dependencies": list(row["dependencies"]),
        "dependencyKinds": dict(row["dependency_kinds"]),
        "frozen": dict(row["frozen"] or {}),
        "startCriteria": [dict(each) for each in row["start_criteria"]],
        "start_criteria": start_criteria.authored(row["start_criteria"]),
        "needsAttention": _asked(_pending(row)),
        "ask": row["ask"],
        "stuck": row["stuck"],
        "comments": comments,
        "assignee": row["holder"],
        "session": row["holder"] or _session(row["notes"], comments),
        "createdBy": row["created_by"] or "",
        "aliases": list(row["aliases"]),
        **_owned_from(row),
    }


def _typed(record: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of `record` the lane rules judge beyond its front matter: its description, plan, notes, ask text, criteria (all,
    checked, and unchecked but not struck) and comments as the record holds them, never as a file renders them."""
    items = record.get("acceptanceCriteria") or []
    unchecked = [item for item in items if not resolved(item)]
    return {
        "description": record.get("description") or "",
        "plan": record.get("plan") or "",
        "notes": record.get("notes") or "",
        "needs_attention": record.get("needsAttention") or "",
        "stuck_lifts": (record.get("stuck") or {}).get("lifted_by") or [],
        "operator_answer": (start_criteria.answer_of(record.get("startCriteria") or []) or {}).get("evidence") or "",
        "owed_answer": start_criteria.OPERATOR_ANSWER
        if start_criteria.unanswered(record.get("startCriteria") or [])
        else "",
        "acceptance_criteria": [item["text"] for item in items],
        "checked_criteria": [item["text"] for item in items if item["checked"]],
        "unchecked_criteria": [item["text"] for item in unchecked],
        "unchecked_word_criteria": [item["text"] for item in unchecked if worded(item)],
        "sign_off_criteria": [item["text"] for item in items if signs_off(item)],
        "merge_criteria": [item["text"] for item in items if counts_merge(item)],
        "risk_names": [risk["name"] for risk in record.get("risks") or []],
        "open_risk_names": [risk["name"] for risk in record.get("risks") or [] if risk["state"] == "OPEN"],
        "comments": [item["text"] for item in record.get("comments") or []],
    }


def _front_of(record: Mapping[str, Any]) -> dict:
    """The front matter a task file would hold for `record`."""
    frontmatter: dict[str, Any] = {"id": record["id"]}
    if record.get("uuid"):
        frontmatter["uuid"] = record["uuid"]
    spelled = _Spelled.verbatim(record["status"])
    for field in (*_SCALARS, *SHAPE, "status", *_MARKS, "frozen", "startCriteria", "ask", "stuck", *_LISTS):
        if record.get(field) and (
            field != "tier" or record[field] == OVERRIDE
        ):  # any other tier is derived, not stored
            _set_front(frontmatter, field, record[field], spelled)
    frontmatter |= {
        key: record[field] for key, field in (("created_by", "createdBy"), ("aliases", "aliases")) if record.get(field)
    }
    if proofs := _proofs(record.get("acceptanceCriteria") or []):
        frontmatter[_PROOFS] = proofs
    return frontmatter


def _file_of(record: Mapping[str, Any]) -> tuple[dict, str]:
    """The front matter and body a task file would hold for `record`, as the board rules read a file."""
    frontmatter = _front_of(record)
    body = ""
    for field in _TEXT_SECTIONS:
        if record.get(field):
            body = _set_text(body, field, record[field])
    for field, (marker, heading, _) in _CHECKLISTS.items():
        if record.get(field):
            lines = "".join(
                f"- [{'x' if item['checked'] else ' '}] #{item['n']} {item['text']}\n" for item in record[field]
            )
            body = _marked(body, marker, heading, "\n" + lines)
    if record["comments"]:
        body = _appended_comments(
            body,
            [(item["text"], item.get("author") or OPERATOR, item.get("created") or "") for item in record["comments"]],
        )
    return frontmatter, body
