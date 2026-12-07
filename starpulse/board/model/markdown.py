"""A Task as markdown: a rendering of its record, which is never state."""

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


def section_set(description: str, heading: str, content: str) -> str:
    """`description` with its `## <heading>` section replaced by `content`, or ending with it when it had none."""
    return f"{section_drop(description, heading)}\n\n## {heading}\n\n{content.strip()}".strip()


def section_drop(description: str, heading: str) -> str:
    """`description` without its `## <heading>` section."""
    return re.sub(rf"^## {re.escape(heading)}\s*$.*?(?=^## |\Z)", "", description, flags=re.MULTILINE | re.DOTALL).strip()


_NEEDS_ATTENTION = re.compile(
    r"^## Needs attention[ \t]*\n(.*?)(?=^## |<!-- SECTION:DESCRIPTION:END -->|\Z)", re.DOTALL | re.MULTILINE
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
ARCHIVE_ANSWER = re.compile(_CHOICE + r"archive\b", re.IGNORECASE | re.DOTALL)
#: An answer comment choosing to redeliver.
REDELIVER_ANSWER = re.compile(_CHOICE + r"redeliver\b", re.IGNORECASE | re.DOTALL)
#: An answer comment choosing to wait.
WAIT_ANSWER = re.compile(_CHOICE + r"wait\b", re.IGNORECASE | re.DOTALL)

#: A transcript-proven citation, `{harness}:{session}#{uuid}` with the session captured: an `agent:` one is an agent's own words.
PROVEN_CITATION = r"(?!agent:)\w+:([\w-]+)#[\w-]+"
_OPERATOR_ANSWER = re.compile(rf"(?m)^Operator answer \({PROVEN_CITATION}\): ")
_AGENT_ANSWERED = re.compile(r"(?m)^Operator answer \(agent:")


def operator_answered(text: str) -> bool:
    """Whether `text`'s `## Needs attention` section carries a proven `Operator answer` line, never an `agent:` one."""
    found = _NEEDS_ATTENTION.search(text)
    return bool(found and _OPERATOR_ANSWER.search(found.group(1)))


def agent_answered(text: str) -> bool:
    """Whether `text`'s `## Needs attention` section carries an `agent:` answer line and no proven one."""
    found = _NEEDS_ATTENTION.search(text)
    return bool(found and _AGENT_ANSWERED.search(found.group(1)) and not _OPERATOR_ANSWER.search(found.group(1)))


def answer_session(section: str) -> str:
    """The session the last `Operator answer` line of a `## Needs attention` section cites, else empty."""
    cited = _OPERATOR_ANSWER.findall(section)
    return cited[-1] if cited else ""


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
