"""A policy: its name, whether it is on and its bindings, each a hook point, a condition on stored data and one action
the engine provides. A write takes the document; a read answers it with the policy's `id` and `version`."""

from collections.abc import Iterator
from typing import Annotated, Literal, Self, get_args

from pydantic import Field, JsonValue, StrictBool, StringConstraints, model_validator

from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.api.dto.requests import NewCriterion
from starpulse.contracts.policies.guards import ADAPTER_MODELS
from starpulse.contracts.tasks.classification import Size
from starpulse.contracts.tasks.task_events import StartCriteria
from starpulse.contracts.values.task_values import AskCase

Text = Annotated[str, Field(min_length=1)]


class TransitionHook(_Request):
    """A move of `machine`, narrowed to an `event`, the state it leaves (`from`) and the state it enters (`to`), each by key."""

    point: Literal["transition"]
    machine: Text
    event: Text | None = None
    from_: Text | None = Field(None, alias="from")
    to: Text | None = None


class TaskChangeHook(_Request):
    """A change of a task's `field`, narrowed to the new `value`."""

    point: Literal["task_change"]
    field: Text
    value: JsonValue = None


class ConditionHook(_Request):
    """What becomes true while the task is in `lane` (a lane key): a `fact` the task actor derives by name, or with none,
    the binding's `condition` on the task's stored fields."""

    point: Literal["condition"]
    lane: Text
    fact: Text | None = None


class WriteHook(_Request):
    """A write that lands a task in a state of `to`, leaves it in one with `while_`, takes it from one in `from_`, or creates it
    (`create`); no key at all, or `write`, is every write. A state is a name, a label or a key."""

    point: Literal["write"]
    to: Text | list[Text] | None = None
    from_: Text | list[Text] | None = Field(None, alias="from")
    while_: StrictBool = Field(False, alias="while")
    create: StrictBool = False
    write: StrictBool = False


#: What a clause can speak about: StarPulse's own models, then those its adapters report. An owner declares none.
SUBJECTS = (
    *("task", "session", "workspace", "criterion", "dependency_link", "milestone"),
    *(model for models in ADAPTER_MODELS.values() for model in models),
)


#: The subjects a moment holds at most one record of, so every test of one of their fields reads one value.
ONE_RECORD_SUBJECTS = ("task", "session", "workspace", "milestone")


class Clause(_Request):
    """One test of a stored field. `all_match` holds when the field is a non-empty list whose every item the regular
    expression `value` finds."""

    subject: Literal[SUBJECTS]  # ty: ignore[invalid-type-form]
    field: Text
    op: Literal["is", "is_not", "in", "has", "all_match", "set", "unset"]
    value: JsonValue = None


class Condition(_Request):
    """A group of blocks, under exactly one of `all` (each holds), `any` (one or more holds) and `none` (no one holds); a
    block is a clause or another group."""

    all_: list[Clause | Condition] | None = Field(None, alias="all")
    any_: list[Clause | Condition] | None = Field(None, alias="any", min_length=1)
    none_: list[Clause | Condition] | None = Field(None, alias="none", min_length=1)

    @model_validator(mode="after")  # noqa: V105 -- pydantic runs it
    def _one_group(self) -> Self:
        given = [getattr(self, name) for name in self.model_fields_set]
        if len(given) != 1 or given[0] is None:
            raise ValueError("a condition has one of all, any and none")
        return self

    def clauses(self) -> Iterator[Clause]:
        """Every clause in the group, however deep."""
        for block in self.all_ or self.any_ or self.none_ or []:
            if isinstance(block, Clause):
                yield block
            else:
                yield from block.clauses()


#: What a write rule's clause can speak about.
WRITE_SUBJECTS = (
    *("task", "task_before", "dependency_link", "named_task", "added_dependency"),
    *("linked_pull_request", "added_pull_request", "pull_request", "trail"),
)


class WriteClause(_Request):
    """One test a write rule makes of the task it leaves, the one it replaces or what the board holds about them."""

    subject: Literal[WRITE_SUBJECTS]  # ty: ignore[invalid-type-form]
    field: Text
    op: Literal[
        "is",
        "is_not",
        "in",
        "has",
        "all_match",
        "set",
        "unset",
        "matches",
        "no_match",
        "at_least",
        "unchanged",
        "no_more",
        "retained",
        "last_after",
    ]
    value: JsonValue = None


class WriteCondition(_Request):
    """A write rule's group of blocks, under exactly one of `all`, `any` and `none`."""

    all_: list[WriteClause | WriteCondition] | None = Field(None, alias="all", min_length=1)
    any_: list[WriteClause | WriteCondition] | None = Field(None, alias="any", min_length=1)
    none_: list[WriteClause | WriteCondition] | None = Field(None, alias="none", min_length=1)

    @model_validator(mode="after")  # noqa: V105 -- pydantic runs it
    def _one_group(self) -> Self:
        given = [getattr(self, name) for name in self.model_fields_set]
        if len(given) != 1 or given[0] is None:
            raise ValueError("a condition has one of all, any and none")
        return self

    def clauses(self) -> Iterator[WriteClause]:
        """Every clause in the group, however deep."""
        for block in self.all_ or self.any_ or self.none_ or []:
            if isinstance(block, WriteClause):
                yield block
            else:
                yield from block.clauses()


class MakeWorkspaceAction(_Request):
    kind: Literal["make_workspace"]


class LaunchAction(_Request):
    kind: Literal["launch"]
    prompt: Text | None = None


class SendMessageAction(_Request):
    kind: Literal["send_message"]
    text: Text


class SleepAction(_Request):
    kind: Literal["sleep"]


class WakeAction(_Request):
    kind: Literal["wake"]


class FreezeAction(_Request):
    kind: Literal["freeze"]


class ThawAction(_Request):
    kind: Literal["thaw"]


class StopAction(_Request):
    kind: Literal["stop"]


class RemoveWorkspaceAction(_Request):
    kind: Literal["remove_workspace"]


class ActionAskCase(_Request):
    """The texts of one case of an ask, each replacing the ask's own where it is given."""

    happened: Text | None = None
    blocker: Text | None = None
    options: Annotated[list[Text], Field(min_length=2, max_length=5)] | None = None
    question: Text | None = None


class ActionAsk(_Request):
    """What a board move by a policy asks the operator. `{task}` in a text is the task's key, `{reason}` the reason of the
    failed action the moment reports, or of the fact a watch holds. A watch also fills what its fact finds: `{criteria}`
    (`sign_off_owed`, `open_criteria`), `{pulls}` and `{replacements}` (`closed_pulls`), `{days}`, `{sle}` and
    `{gate}` (`overdue`), and `{what}` (`failed_start`, `lost_again`)."""

    happened: Text
    blocker: Text
    options: Annotated[list[Text], Field(min_length=2, max_length=5)]
    question: Text
    cases: dict[
        Literal[AskCase.REPLACED, AskCase.PARTLY_REPLACED, AskCase.OPEN_CRITERIA, AskCase.HOOK_BLOCKED], ActionAskCase
    ] = Field(default_factory=dict)
    """A watch's words for a case of its fact, over those above."""


class PostEventAction(_Request):
    kind: Literal["post_event"]
    machine: Text
    event: Text
    wake_holder: bool = True
    """False for a board move out of Review that neither messages, resumes nor starts the task's holder."""
    reason: Text | None = None
    """The comment a board move writes, `{task}` and `{reason}` filled as in `ask`."""
    ask: ActionAsk | None = None
    """What a board move into the attention state asks; without one, the reason is what happened."""


class SetTaskFieldAction(_Request):
    kind: Literal["set_task_field"]
    field: Text
    value: JsonValue


class OpenIncidentAction(_Request):
    kind: Literal["open_incident"]
    type: Text
    key: Text


class PostPullRequestStatusAction(_Request):
    kind: Literal["post_pull_request_status"]
    context: Text
    state: Literal["pending", "success", "failure"]
    description: str | None = None


class ClosePullRequestsAction(_Request):
    kind: Literal["close_pull_requests"]
    drafts_only: StrictBool = False
    comment: str | None = None


class MergePullRequestsAction(_Request):
    kind: Literal["merge_pull_requests"]


class RunCommandAction(_Request):
    kind: Literal["run_command"]
    command: list[str] = Field(min_length=1)


class CreateTaskAction(_Request):
    """File a task into the moment's milestone, on a moment with no task: `{milestone}` and `{milestone_title}` in its
    title, description, labels and Start Criteria subjects read as the milestone's key and title. With Start Criteria it parks
    in Waiting; `task_kind` is the task's `kind`."""

    kind: Literal["create_task"]
    title: Text
    type: str | None = None
    task_kind: str
    size: Size
    labels: list[Text] = Field(default_factory=list)
    description: str = ""
    start_criteria: StartCriteria = Field(default_factory=list)


class AddCriterionAction(NewCriterion):
    """Add this acceptance criterion, unchecked, to the moment's task, once."""

    kind: Literal["add_criterion"]
    #: One line: a checklist item is read back as its first, which would never match the policy's text again.
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\r\n]+$")]


#: One action is one step: a trigger that needs two carries two rules.
Action = Annotated[
    MakeWorkspaceAction
    | LaunchAction
    | SendMessageAction
    | SleepAction
    | WakeAction
    | FreezeAction
    | ThawAction
    | StopAction
    | RemoveWorkspaceAction
    | PostEventAction
    | SetTaskFieldAction
    | OpenIncidentAction
    | PostPullRequestStatusAction
    | ClosePullRequestsAction
    | MergePullRequestsAction
    | RunCommandAction
    | CreateTaskAction
    | AddCriterionAction,
    Field(discriminator="kind"),
]
#: The name of each kind of action.
ACTION_KINDS: tuple[str, ...] = tuple(
    get_args(each.model_fields["kind"].annotation)[0] for each in get_args(get_args(Action)[0])
)


class Refusal(_Request):
    """The outcome of a rule: the write is refused with `reason` (and `skill` to invoke) unless `unless_actor` made it."""

    reason: Text
    skill: str = ""
    unless_actor: list[Text] = Field(default_factory=list)


#: The hook points a write takes.
Hook = Annotated[TransitionHook | TaskChangeHook | ConditionHook | WriteHook, Field(discriminator="point")]


class Binding(_Request):
    """A hook point, a condition and one outcome: an `action` the engine runs, or a `refuse` that stops the write before it lands.
    A refusal's condition is when it refuses; an action's is when it acts."""

    name: Text
    hook: Hook
    condition: Condition | WriteCondition | None = None
    action: Action | None = None
    refuse: Refusal | None = None

    @model_validator(mode="after")
    def _one_outcome(self) -> Self:
        if (self.action is None) == (self.refuse is None):
            raise ValueError("a binding has an action or a refuse, and not both")
        if self.refuse is not None and self.hook.point != "write":
            raise ValueError("a refuse binding is on a write hook point")
        if isinstance(self.hook, ConditionHook) and self.hook.fact is None and self.condition is None:
            raise ValueError("a condition hook point takes a fact or a condition")
        if isinstance(self.hook, WriteHook) and self.refuse is None:
            raise ValueError("a write hook point takes a refuse outcome")
        if self.action is not None and self.condition is not None and not isinstance(self.condition, Condition):
            raise ValueError("an action binding's condition is {all|any|none: [blocks]} or left out")
        return self


class EngineRoles(_Request):
    """A policy's `roles` section: the role key each meaning the engine acts on names."""

    ready: Text | None = None
    waiting: Text | None = None
    working: Text | None = None
    review: Text | None = None
    attention: Text | None = None


class PolicyDocument(_Request):
    """A whole policy: `POST /api/v1/policies` creates one, and `PATCH /api/v1/policies/{name}` changes only the fields it
    names. Off, none of its bindings act; with a `requires` adapter not enabled, they do not either."""

    name: Text
    on: StrictBool
    requires: list[Text] | None = None
    bindings: list[Binding]
    roles: EngineRoles | None = Field(default=None, description="The role key each meaning the engine acts on names.")


class Policy(_Api):
    """A policy as the version that governs holds it. `version` is the hash of its name, `on`, `requires` and bindings.
    `missing` names the adapters `requires` lists that are not enabled, so the policy is skipped."""

    id: str
    name: str
    on: bool
    requires: list[str] | None = None
    missing: list[str] | None = None
    bindings: list[Binding]
    roles: EngineRoles | None = None
    version: str
