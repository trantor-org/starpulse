"""A Task as markdown: a rendering of its record, and the break-glass edit that imports a changed rendering (D5).

The rendering is never state. `render` draws the record; `imported` reads an edited rendering back as the record's
field changes, which the board writes as Events by the operator, marked break-glass. A rendering the reader cannot map
back (a section removed or added, a status changed) is refused whole, naming what it cannot map."""

import re
from collections.abc import Mapping, Sequence
from typing import Any

Record = Mapping[str, Any]

#: The one-line fields under the title, as `- Label: value`, by record field. A list is comma-separated.
_LINES = {
    "type": "Type",
    "priority": "Priority",
    "impact": "Impact",
    "urgency": "Urgency",
    "tier": "Tier",
    "milestone": "Milestone",
    "labels": "Labels",
    "dependencies": "Dependencies",
    "references": "References",
    "documentation": "Documentation",
    "modifiedFiles": "Modified Files",
}
#: The text sections, each a heading over the field's text.
_TEXT = {
    "description": "Description",
    "plan": "Implementation Plan",
    "notes": "Implementation Notes",
    "finalSummary": "Final Summary",
}
#: The checklist sections: items as `- [ ] #N text`.
_CHECKLISTS = {"acceptanceCriteria": "Acceptance Criteria", "definitionOfDone": "Definition of Done"}
_OWN = {*_TEXT.values(), *_CHECKLISTS.values()}
_STATUS = "Status"
_ITEM = re.compile(r"^- \[([ xX])\](?: #(\d+))? ?(.*)$")
_LINE = re.compile(r"^- ([^:]+): ?(.*)$")


class MarkdownRefusedError(ValueError):
    """An edited rendering the import cannot map back to the Task's fields."""


def _joined(value: Any) -> str:
    return ", ".join(value) if isinstance(value, list) else str(value or "")


def render(record: Record) -> str:
    """`record` as markdown: the title, a line per field, then every section, empty ones included so a removal shows."""
    lines = [f"# {record.get('title', '')}", "", f"- {_STATUS}: {record.get('status') or ''}"]
    lines += [f"- {label}: {_joined(record.get(field))}" for field, label in _LINES.items()]
    for field, heading in _TEXT.items():
        lines += ["", f"## {heading}", "", str(record.get(field) or "")]
    for field, heading in _CHECKLISTS.items():
        lines += ["", f"## {heading}", ""]
        lines += [f"- [{'x' if item.get('checked') else ' '}] #{item['n']} {item['text']}" for item in record[field]]
    return "\n".join(lines).rstrip("\n") + "\n"


def _sections(text: str) -> tuple[str, dict[str, str]]:
    """The head above the first `## ` heading and each section's body by heading; a repeated heading is refused.

    A `## ` line that is no Task heading inside a text section is that section's own text (a description's sub-heading).
    """
    head: list[str] = []
    sections: dict[str, list[str]] = {}
    into = head
    in_text = False
    for line in text.splitlines():
        heading = line[3:].strip()
        if line.startswith("## ") and not (in_text and heading not in _OWN):
            if heading in sections:
                raise MarkdownRefusedError(f"the section '{heading}' appears twice")
            into = sections[heading] = []
            in_text = heading in _TEXT.values()
        else:
            into.append(line)
    return "\n".join(head), {heading: "\n".join(body).strip("\n") for heading, body in sections.items()}


def section_set(description: str, heading: str, content: str) -> str:
    """`description` with its `## <heading>` section replaced by `content`, or ending with it when it had none."""
    return f"{section_drop(description, heading)}\n\n## {heading}\n\n{content.strip()}".strip()


def section_drop(description: str, heading: str) -> str:
    """`description` without its `## <heading>` section."""
    return re.sub(rf"^## {re.escape(heading)}\s*$.*?(?=^## |\Z)", "", description, flags=re.M | re.S).strip()


_NEEDS_ATTENTION = re.compile(
    r"^## Needs attention[ \t]*\n(.*?)(?=^## |<!-- SECTION:DESCRIPTION:END -->|\Z)", re.S | re.M
)


def needs_attention_text(text: str) -> str:
    """The body of `text`'s `## Needs attention` section, else empty."""
    found = _NEEDS_ATTENTION.search(text)
    return found.group(1).strip() if found else ""


def requested_by(request: str) -> str:
    """Who a freeze or unfreeze `request` comment names as its requester, else empty."""
    found = re.search(rf"(?m)^{re.escape(REQUESTED_BY)} (.+)$", request)
    return found.group(1).strip() if found else ""


def request_reason(request: str, marker: str) -> str:
    """The words a `marker` request comment gives, without its `Requested by:` line."""
    return request.removeprefix(marker).partition(f"\n{REQUESTED_BY}")[0].strip(" :\n")


def needs_attention_reason(text: str) -> str:
    """The first line of `text`'s `## Needs attention` section, else empty."""
    return needs_attention_text(text).partition("\n")[0].strip()


#: The openers of the comments a park writes: the task actor reads the newest one as a request to move the task.
WAIT_REQUEST = "Wait requested:"
ASK_REQUEST = "Ask requested:"
ARCHIVE_REQUEST = "Archive requested:"
MOVE_REQUEST = "Move requested:"
FREEZE_REQUEST = "Freeze requested:"
UNFREEZE_REQUEST = "Unfreeze requested:"
#: The line a freeze or unfreeze request ends on: who asked, written by the server, so the task actor records and checks it.
REQUESTED_BY = "Requested by:"
NO_MERGE = "No merge needed:"
#: A comment the reopening check writes once its failure clears without a change: the earlier merge is the delivery again.
REOPEN_CLEARED = "Reopen cleared:"
#: The opener of the comment a close to Done with a reason writes, its reason after it and a
#: `REQUESTED_BY` line naming the writer: a board's Done guard may admit a close only beside it.
CLOSE_REASON = "Closed with a reason:"
#: A comment recording the operator's answer: `backlog-task answer`'s line, or the audit comment of a relayed answer.
ANSWER_COMMENT = re.compile(r"\W*Operator answer\b")
#: What precedes an answer's choice: its opening words, or the option a relayed decision card names `Chosen:`.
_CHOICE = r"\A\W*Operator answer\b(?:\s*(?:\([^)]*\))?:|.*?(?<!Not )\bChosen:)\s*"
#: An answer comment choosing to archive.
ARCHIVE_ANSWER = re.compile(_CHOICE + r"archive\b", re.I | re.S)
#: An answer comment choosing to redeliver.
REDELIVER_ANSWER = re.compile(_CHOICE + r"redeliver\b", re.I | re.S)
#: An answer comment choosing to wait.
WAIT_ANSWER = re.compile(_CHOICE + r"wait\b", re.I | re.S)

_OPERATOR_ANSWER = re.compile(r"(?m)^Operator answer \(\w+:[\w-]+#[\w-]+\): ")


def operator_answered(text: str) -> bool:
    """Whether `text`'s `## Needs attention` section carries an `Operator answer` line."""
    found = _NEEDS_ATTENTION.search(text)
    return bool(found and _OPERATOR_ANSWER.search(found.group(1)))


_BLOCKER = re.compile(r"Blocker:\s*\w")
_OPTIONS = re.compile(r"Options:\s*\w")


def attention_reason(fact: str, blocker: str, options: Sequence[str], ask: str) -> str:
    """The Needs attention reason a card is answered from: what `fact` holds, `blocker`, the operator's `options`, then `ask`."""
    return f"{fact.rstrip('. ')}. Blocker: {blocker.rstrip('. ')}. Options: {'; '.join(options)}. {ask}"


def names_blocker_and_options(reason: str) -> bool:
    """Whether `reason` names its blocker, then the operator's options, and ends in the ask."""
    text = reason.strip()
    blocker = _BLOCKER.search(text)
    return text.endswith("?") and blocker is not None and _OPTIONS.search(text, blocker.end()) is not None


def _checklist(body: str, heading: str) -> list[dict[str, Any]]:
    """The items `body` lists, each numbered as it was or new when it has no number; a line that is no item is refused."""
    items = []
    for line in filter(str.strip, body.splitlines()):
        found = _ITEM.match(line)
        if found is None:
            raise MarkdownRefusedError(f"the section '{heading}' holds a line that is no checklist item: {line}")
        mark, number, text = found.groups()
        item = {"text": text, "checked": mark != " "}
        items.append({"n": int(number), **item} if number else item)
    return items


def _same(items: list[dict[str, Any]], before: list[dict[str, Any]]) -> bool:
    return [(item.get("n"), item["text"], item["checked"]) for item in items] == [
        (item["n"], item["text"], bool(item.get("checked"))) for item in before
    ]


def imported(text: str, record: Record) -> dict[str, Any]:
    """The field changes that take `record` to the edited rendering `text`; `{}` when it changed nothing.

    Refused as `MarkdownRefusedError`, naming the section or line: a missing or unknown section, a missing or unknown field
    line, a blank title, or a changed status (a move is a Transition, never an edit).
    """
    head, sections = _sections(text)
    title, lines = _head(head)
    wanted = {*_TEXT.values(), *_CHECKLISTS.values()}
    if missing := [heading for heading in (*_TEXT.values(), *_CHECKLISTS.values()) if heading not in sections]:
        raise MarkdownRefusedError(f"the section '{missing[0]}' was removed; empty it instead of removing it")
    if unknown := [heading for heading in sections if heading not in wanted]:
        raise MarkdownRefusedError(f"the section '{unknown[0]}' is not one a Task has")
    changes: dict[str, Any] = {}
    if title != record.get("title"):
        changes["title"] = title
    for field, label in _LINES.items():
        value = lines.pop(label, None)
        if value is None:
            raise MarkdownRefusedError(f"the line '{label}' was removed; blank it instead of removing it")
        current = record.get(field)
        after: Any = [part.strip() for part in value.split(",") if part.strip()] if isinstance(current, list) else value
        if after != (current if isinstance(current, list) else _joined(current)):
            changes[field] = after
    if (status := lines.pop(_STATUS, None)) is None:
        raise MarkdownRefusedError(f"the line '{_STATUS}' was removed")
    if status != (record.get("status") or ""):
        raise MarkdownRefusedError(f"the line '{_STATUS}' changed; a move is not an edit")
    if lines:
        raise MarkdownRefusedError(f"the line '{next(iter(lines))}' is not a field a Task has")
    for field, heading in _TEXT.items():
        if sections[heading] != str(record.get(field) or "").strip("\n"):
            changes[field] = sections[heading]
    for field, heading in _CHECKLISTS.items():
        items = _checklist(sections[heading], heading)
        if not _same(items, record[field]):
            changes[field] = items
    return changes


def _head(head: str) -> tuple[str, dict[str, str]]:
    """The title and the `- Label: value` lines above the first section."""
    title, lines = None, {}
    for line in filter(str.strip, head.splitlines()):
        if line.startswith("# ") and title is None:
            title = line[2:].strip()
        elif found := _LINE.match(line):
            lines[found.group(1).strip()] = found.group(2).strip()
        else:
            raise MarkdownRefusedError(f"the line '{line}' above the sections is not a field")
    if not title:
        raise MarkdownRefusedError("the title is blank")
    return title, lines
