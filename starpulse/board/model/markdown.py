"""A Task as markdown: a rendering of its record, which is never state."""

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # annotation only: a native board loads no pydantic model
    from starpulse.contracts.operator_ask import OperatorAsk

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
_STATUS = "Status"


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


#: What an archive comment, and an agent's request to archive, opens with ahead of the reason.
ARCHIVED_PREFIX = "Archived:"
#: The opener of the note an archive writes on each dependent it unlinks: a note, never a request, so a request stays the newest.
DEPENDENCY_REMOVED = "Removed dependency on"
#: The line a close with a reason ends on: who asked, written by the server.
REQUESTED_BY = "Requested by:"
#: A comment the reopening check writes once its failure clears without a change: the earlier merge is the delivery again.
REOPEN_CLEARED = "Reopen cleared:"
#: The opener of the comment a close to Done with a reason writes, its reason after it and a
#: `REQUESTED_BY` line naming the writer: a board's Done guard may admit a close only beside it.
CLOSE_REASON = "Closed with a reason:"


def attention_ask(fact: str, blocker: str, options: Sequence[str], question: str) -> OperatorAsk:
    """The ask of a park the board makes itself: what `fact` holds, `blocker`, the operator's `options` and the
    `question`, each on one line."""
    return {
        "happened": " ".join(fact.split()),
        "blocker": " ".join(blocker.split()),
        "options": list(options),
        "question": question,
    }
