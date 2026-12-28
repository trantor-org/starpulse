"""The names of a task's fields: the one a writer writes a field under, and the one the fold holds it by."""

from starpulse.contracts.tasks.classification import SHAPE
from starpulse.event_log.readmodel.fold import IDENTITY_KEYS

__all__ = ["FIELD_NAMES", "RECORD_FIELDS"]

#: The record's keys that are the fold's own Task fields, by the fold's name.
RECORD_FIELDS: dict[str, str] = {
    "title": "title",
    "type": "type",
    "status": "state",
    "priority": "priority",
    "milestone": "milestone",
    "description": "description",
    "plan": "plan",
    "notes": "notes",
    "finalSummary": "final_summary",
    "labels": "labels",
    "dependencies": "dependencies",
    "references": "references",
    "documentation": "documentation",
    "modifiedFiles": "modified_files",
    "startCriteria": "start_criteria",
    "ask": "ask",
    "stuck": "stuck",
    "risks": "risks",
    "lensNotes": "lens_notes",
    **{field: field for field in SHAPE},
    **IDENTITY_KEYS,
}
#: A task row's field by the name a writer writes it under.
FIELD_NAMES = {name: key for key, name in RECORD_FIELDS.items()}
