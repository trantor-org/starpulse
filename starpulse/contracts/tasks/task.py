"""The one Task model: every field a request, an Event, a read-model row or a response carries about a task, typed once.

A surface (the create body, the edit body, the task response, the read-model columns, an Event payload) names a
task field by the name it has on the wire or in its table. `ALIASES` maps each name that is not the canonical one,
and `tests/unit/contracts/test_task_model.py` fails on a name or a type the model does not define.
"""

from typing import TypedDict

from pydantic import AwareDatetime, BaseModel, ConfigDict, JsonValue

from starpulse.contracts.api.dto.task.fields import ChecklistItem, Title
from starpulse.contracts.tasks.classification import Effort, Model, Priority, Size
from starpulse.contracts.tasks.events import FrozenEdit, StartCriteria
from starpulse.contracts.tasks.lens_note import LensNote
from starpulse.contracts.tasks.operator_ask import OperatorAsk, StuckMark
from starpulse.contracts.tasks.risk import Risk
from starpulse.contracts.tasks.routing import Level
from starpulse.contracts.tasks.tiers import Override

__all__ = ["ALIASES", "EXTRA", "FORMS", "Comment", "Task", "TaskWait"]


class Comment(TypedDict):
    """One comment on a task: who wrote it, when and what."""

    at: AwareDatetime
    actor: str
    text: str


class Task(BaseModel):
    """A task, as the board stores it. Text a person writes (`description`, `plan`, `notes`, `final_summary`) stays prose.

    A field the `tasks` table holds as NULL until something sets it (the routing fields, the milestone, `frozen`) takes
    None; `tests/unit/contracts/test_task_model.py` fails when a column's nullability differs from its field's.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    uuid: str
    aliases: list[str]
    title: Title
    description: str
    plan: str
    notes: str
    final_summary: str
    needs_attention: str
    ask: OperatorAsk | None
    stuck: StuckMark | None
    status: str
    assignee: str
    model: Model | None
    effort: Effort | None
    type: str
    priority: Priority | None
    impact: Level | None
    urgency: Level | None
    tier: Override | None
    kind: str | None
    size: Size | None
    start_criteria: StartCriteria
    milestone: str | None
    source: str | None
    follows: str | None
    created_by: str | None
    caused_by: str | None
    #: None while never written, which `risk_state` tells apart from a list of none.
    risks: list[Risk] | None
    lens_notes: list[LensNote] | None
    labels: list[str]
    dependencies: list[str]
    dependency_needs: list[str]
    references: list[str]
    documentation: list[str]
    modified_files: list[str]
    acceptance_criteria: list[ChecklistItem]
    definition_of_done: list[ChecklistItem]
    actor_memory: dict[str, JsonValue]
    frozen: FrozenEdit | None
    archived: bool
    archived_on: AwareDatetime | None
    comments: list[Comment]
    created_on: AwareDatetime
    updated_on: AwareDatetime
    #: Who last changed the row, "" when no one is known.
    updated_by: str = ""


class TaskWait(BaseModel):
    """One thing a task waits on, as the `task_waits` table stores it: `kind` `task` naming the task by `id`, `n` its
    place in the dependencies, or `event` or `milestone` holding the Start Criteria `entry`, `n` its place in them."""

    model_config = ConfigDict(extra="forbid")

    id: str
    task_id: str
    kind: str
    n: int
    met: bool
    depends_on_task_id: str | None
    dependency_kind: str
    source: str | None
    entry: dict[str, JsonValue] | None


#: The names a write body gives a field other than its canonical one. The ones below spell a record field in camel case.
_WRITE = {
    "finalSummary": "final_summary",
    "needsAttention": "needs_attention",
    "causedBy": "caused_by",
    "lensNotes": "lens_notes",
    "dependencyNeeds": "dependency_needs",
    "modifiedFiles": "modified_files",
    "acceptanceCriteria": "acceptance_criteria",
    "definitionOfDone": "definition_of_done",
    "actorMemory": "actor_memory",
    "startCriteria": "start_criteria",
}

#: Per surface, each name it gives a field other than its canonical one.
ALIASES: dict[str, dict[str, str]] = {
    "create": _WRITE,
    "edit": _WRITE,
    "response": {
        "state": "status",
        "criteria": "acceptance_criteria",
        "created": "created_on",
        "updated_at": "updated_on",
    },
    "column": {"state": "status", "milestone_id": "milestone"},
    "event": {"state": "status", "criteria": "acceptance_criteria"},
}

#: Per surface, the fields it holds that are not task data: a write's own controls, a view's derived values, a row's
#: bookkeeping.
EXTRA: dict[str, frozenset[str]] = {
    "create": frozenset({"task", "skill", "blocks", "relations"}),
    "edit": frozenset({"appendNotes", "parkNote", "planReason", "answer", "approve", "approvals", "relations"}),
    "response": frozenset(
        {
            "session_activity",
            "prs",
            "delivered",
            "runs",
            "task",
            "steps",
            "trail",
            "active",
            "pause_reason",
            "readable",
            "skill",
            "previous",
            "moves",
            "entered",
            "workable",
            "workable_since",
            "stored",
            "awaiting",
            "blocked_reason",
            "resume_held",
            "slot_wanted",
            "waiting_for_room",
            "reply_owed",
            "riskState",
        }
    ),
    "column": frozenset(
        {
            "seq",
            "version",
            "plan_revisions",
            "state_times",
            "completed_on",
            "pins",
            "lane_request",
            "seed",
            "phase_id",
            "phase_entered_on",
            "substate_id",
            "skill_id",
            "prs",
            "previous_id",
            "state_id",
            "entered_on",
            "key_label",  # the four spell `id`, and the store holds them equal
            "key_zeros",
            "key_number",
            "key_suffix",
        }
    ),
    "event": frozenset({"meta", "dependency_kinds"}),  # a mark is stored on its dependency's link row
}

#: Per surface, the fields it takes in another form than the record holds them in, by design: a create takes criteria
#: as text where the record holds items, and a create and an edit take `source` as `{producer, key}` where the record
#: holds `producer:key`. An Event holds both criteria lists as one list tagged by kind, with evidence,
#: and a comment with the stamp its task file showed.
FORMS: dict[str, frozenset[str]] = {
    "create": frozenset({"acceptanceCriteria", "definitionOfDone", "source"}),
    "edit": frozenset({"source"}),
    "event": frozenset({"criteria", "comments"}),
}
