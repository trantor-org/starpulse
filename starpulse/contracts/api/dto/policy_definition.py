"""A policy: its name, whether it is on and its bindings, each its hook points, a condition on stored data and one action
the engine provides. A write takes the document; a read answers it with the policy's `id` and `version`."""

from collections.abc import Iterator
from typing import Annotated, Any, Literal, Self, get_args

from pydantic import Field, JsonValue, StrictBool, StringConstraints, model_validator

from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.api.dto.requests import NewCriterion
from starpulse.contracts.policies.guards import ADAPTER_MODELS
from starpulse.contracts.tasks.classification import Size
from starpulse.contracts.tasks.events import StartCriteria
from starpulse.contracts.values.pull_values import CommitStatus
from starpulse.contracts.values.task_values import AskCase

Text = Annotated[str, Field(min_length=1)]


class TransitionHook(_Request):
    """A move of `machine`, narrowed to an `event`, the state it leaves (`from`) and the state it enters (`to`), each by key."""

    point: Literal["transition"] = Field(description="Always `transition`: the binding acts when something moves.")
    machine: Text = Field(description="The machine whose moves it acts on.")
    event: Text | None = Field(None, description="The one event it acts on; null for any.")
    from_: Text | None = Field(None, alias="from", description="The key of the state the move leaves; null for any.")
    to: Text | None = Field(None, description="The key of the state the move enters; null for any.")


class TaskChangeHook(_Request):
    """A change of a task's `field`, narrowed to the new `value`. Recording a named result is a change of `checkResults`,
    its value the name."""

    point: Literal["task_change"] = Field(
        description="Always `task_change`: the binding acts when a field of a task changes."
    )
    field: Text = Field(description="The task field it watches.")
    value: JsonValue = Field(None, description="The new value it acts on; null for any.")


class ConditionHook(_Request):
    """What becomes true while the task is in `lane` (a lane key): a `fact` the task actor derives by name, or with none,
    the binding's `condition` on the task's stored fields."""

    point: Literal["condition"] = Field(
        description="Always `condition`: the binding acts when something becomes true of a task in a lane."
    )
    lane: Text = Field(description="The key of the lane the task is in.")
    fact: Text | None = Field(
        None,
        description="The name of the fact the task actor works out about the task; null when the binding's `condition` "
        "says what must be true.",
    )


class WriteHook(_Request):
    """A write that lands a task in a state of `to`, leaves it in one with `while_`, takes it from one in `from_`, or creates it
    (`create`); no key at all, or `write`, is every write. A state is a name, a label or a key."""

    point: Literal["write"] = Field(description="Always `write`: the binding judges a write to a task before it lands.")
    to: Text | list[Text] | None = Field(
        None, description="The state or states a write must land the task in to be judged; null for any."
    )
    from_: Text | list[Text] | None = Field(
        None,
        alias="from",
        description="The state or states a write must take the task from to be judged; null for any.",
    )
    while_: StrictBool = Field(
        False, alias="while", description="Whether it also judges a write that leaves the task in a state of `to`."
    )
    create: StrictBool = Field(False, description="Whether it judges the write that creates a task.")
    write: StrictBool = Field(False, description="Whether it judges every write.")


#: What a clause can speak about: StarPulse's own models, then those its adapters report. An owner declares none.
SUBJECTS = (
    *("task", "session", "workspace", "criterion", "dependency_link", "milestone", "event"),
    *(model for models in ADAPTER_MODELS.values() for model in models),
)


#: The subjects a moment holds at most one record of, so every test of one of their fields reads one value.
ONE_RECORD_SUBJECTS = ("task", "session", "workspace", "milestone", "event")


class Clause(_Request):
    """One test of a stored field. `all_match` holds when the field is a non-empty list whose every item the regular
    expression `value` finds."""

    subject: Literal[SUBJECTS] = Field(  # ty: ignore[invalid-type-form]
        description="Which record it tests. `event` is the event that fired the binding, its fields those the server "
        "stored, on a `transition` hook point of a machine other than `board`."
    )
    field: Text = Field(
        description="The field of that record it tests. On a pull request, `checkResult.<name>` is the verdict (`PASS`, "
        "`FAIL` or `ERROR`) of the named result at the current head, unset when none counts there. On `task`, it is one "
        "verdict over the pull requests the task delivers: `FAIL` if any is, else `ERROR` if any is, else `PASS` only "
        "where there is one and every one passes, else unset; a closed one is left out while another is not closed."
    )
    op: Literal["is", "is_not", "in", "has", "all_match", "set", "unset"] = Field(
        description="The test: the field equals `value` (`is`) or does not (`is_not`), is one of the list `value` (`in`), "
        "is a list holding `value` (`has`) or whose every item the pattern `value` finds (`all_match`), or has any value "
        "(`set`) or none (`unset`)."
    )
    value: JsonValue = Field(None, description="What the field is tested against; null for `set` and `unset`.")


#: What each key of a condition's group says.
_ALL = "The blocks that must every one hold; null when the group is under another key."
_ANY = "The blocks of which at least one must hold; null when the group is under another key."
_NONE = "The blocks of which not one may hold; null when the group is under another key."


class Condition(_Request):
    """A group of blocks, under exactly one of `all` (each holds), `any` (one or more holds) and `none` (no one holds); a
    block is a clause or another group."""

    all_: list[Clause | Condition] | None = Field(None, alias="all", description=_ALL)
    any_: list[Clause | Condition] | None = Field(None, alias="any", min_length=1, description=_ANY)
    none_: list[Clause | Condition] | None = Field(None, alias="none", min_length=1, description=_NONE)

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
    *("linked_pull_request", "added_pull_request", "referenced_pull_request", "pull_request", "trail"),
)


class WriteClause(_Request):
    """One test a write rule makes of the task it leaves, the one it replaces or what the board holds about them."""

    subject: Literal[WRITE_SUBJECTS] = Field(  # ty: ignore[invalid-type-form]
        description="Which record it tests: the task as the write leaves it (`task`), as it was before "
        "(`task_before`), or one the board holds about them."
    )
    field: Text = Field(
        description="The field of that record it tests. On a pull request subject, `checkResult.<name>` is the verdict "
        "(`PASS`, `FAIL` or `ERROR`) of the named result at the current head, unset when none counts there. On `task` "
        "and `task_before`, it is one verdict over the task's work pull requests: `FAIL` if any is, else `ERROR` if any "
        "is, else `PASS` only where there is one and every one passes, else unset; a closed one is left out while "
        "another is not closed."
    )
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
    ] = Field(
        description="The test. Beside those of a policy condition: the text finds the pattern (`matches`) or does not "
        "(`no_match`), the list has that many items (`at_least`), the field is as it was before the write "
        "(`unchanged`), has no more items than before (`no_more`) or still has each of them (`retained`), or one event "
        "of a trail comes after another (`last_after`)."
    )
    value: JsonValue = Field(None, description="What the field is tested against; null for a test that takes none.")


class WriteCondition(_Request):
    """A write rule's group of blocks, under exactly one of `all`, `any` and `none`."""

    all_: list[WriteClause | WriteCondition] | None = Field(None, alias="all", min_length=1, description=_ALL)
    any_: list[WriteClause | WriteCondition] | None = Field(None, alias="any", min_length=1, description=_ANY)
    none_: list[WriteClause | WriteCondition] | None = Field(None, alias="none", min_length=1, description=_NONE)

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


def _kind(does: str) -> Any:
    """The `kind` of an action that `does` this."""
    return Field(description=f"Which action it is: this one {does}.")


class MakeWorkspaceAction(_Request):
    kind: Literal["make_workspace"] = _kind("makes the folder the task's sessions work in, once until it is removed")


class LaunchAction(_Request):
    kind: Literal["launch"] = _kind("starts a session for the task, or messages the one already running")
    prompt: Text | None = Field(
        None,
        description="The word or words put before the task's key in what the session is told, `{task}` and `{reason}` "
        "filled as in `send_message`; null for `Start`.",
    )


class SendMessageAction(_Request):
    kind: Literal["send_message"] = _kind("sends the task's session a message")
    text: Text = Field(
        description="The message. `{task}` in it is the task's key and `{reason}` the reason of the event that fired "
        "the binding (on a `failed_action` binding, the failed action's reason), empty when there is none."
    )


class SleepAction(_Request):
    kind: Literal["sleep"] = _kind("stops the task's sessions once none is working, and keeps their folder")


class WakeAction(_Request):
    kind: Literal["wake"] = _kind("goes on with the task's kept session, resuming it if it stopped")
    text: Text | None = Field(
        None,
        description="What a running session is told and a stopped one is resumed with, `{task}` and `{reason}` filled "
        "as in a `send_message` text; null to reopen it with nothing to read.",
    )


class FreezeAction(_Request):
    kind: Literal["freeze"] = _kind("halts the task's session where it is")


class ThawAction(_Request):
    kind: Literal["thaw"] = _kind("lets a halted session go on")


class StopAction(_Request):
    kind: Literal["stop"] = _kind("ends each of the task's sessions that has not ended")


class RemoveWorkspaceAction(_Request):
    kind: Literal["remove_workspace"] = _kind("removes the task's folder once the task has ended and no session works")


class ActionAskCase(_Request):
    """The texts of one case of an ask, each replacing the ask's own where it is given."""

    happened: Text | None = Field(None, description="What happened in this case; null keeps the ask's own text.")
    blocker: Text | None = Field(None, description="What stops the work in this case; null keeps the ask's own text.")
    options: Annotated[list[Text], Field(min_length=2, max_length=5)] | None = Field(
        None, description="What the operator can choose in this case; null keeps the ask's own options."
    )
    question: Text | None = Field(None, description="The question in this case; null keeps the ask's own.")


class ActionAsk(_Request):
    """What a board move by a policy asks the operator. `{task}` in a text is the task's key, `{reason}` the reason of the
    failed action the moment reports, or of the fact a watch holds. A watch also fills what its fact finds: `{criteria}`
    (`sign_off_owed`, `open_criteria`), `{pulls}` and `{replacements}` (`closed_pulls`), `{days}`, `{sle}` and
    `{gate}` (`overdue`), and `{what}` (`failed_start`, `lost_again`)."""

    happened: Text = Field(description="What happened.")
    blocker: Text = Field(description="What stops the work.")
    options: Annotated[list[Text], Field(min_length=2, max_length=5)] = Field(
        description="What the operator can choose, the recommendation first."
    )
    question: Text = Field(description="The one question only the operator can answer.")
    cases: dict[
        Literal[AskCase.REPLACED, AskCase.PARTLY_REPLACED, AskCase.OPEN_CRITERIA, AskCase.HOOK_BLOCKED], ActionAskCase
    ] = Field(
        default_factory=dict,
        description="Other words for one case of the fact a watch holds, by case; empty when it reads the same in all.",
    )


class PostEventAction(_Request):
    kind: Literal["post_event"] = _kind("sends a machine an event, which may move the task")
    machine: Text = Field(description="The machine that takes the event.")
    event: Text = Field(description="The event it is sent.")
    wake_holder: bool = Field(
        True,
        description="False for a board move out of Review that neither messages, resumes nor starts the task's holder.",
    )
    reason: Text | None = Field(
        None,
        description="The comment a board move writes, `{task}` and `{reason}` filled as in `ask`; null writes none of "
        "its own.",
    )
    ask: ActionAsk | None = Field(
        None,
        description="What a board move into the attention state asks the operator; null asks only what the moment found.",
    )


class SetTaskFieldAction(_Request):
    kind: Literal["set_task_field"] = _kind("writes one field of the task")
    field: Text = Field(description="The field it writes.")
    value: JsonValue = Field(description="What it writes there; null clears the field.")


class OpenIncidentAction(_Request):
    kind: Literal["open_incident"] = _kind("opens an incident, or joins the open one of that name")
    type: Text = Field(description="What the incident is about: the second part of its name `incident.<type>.<key>`.")
    key: Text = Field(description="Which one it is: the last part of that name.")


class PostPullRequestStatusAction(_Request):
    kind: Literal["post_pull_request_status"] = _kind("posts a status on the task's pull requests")
    context: Text = Field(description="The status's name on the pull request.")
    state: Literal[CommitStatus.PENDING, CommitStatus.SUCCESS, CommitStatus.FAILURE] = Field(
        description="What the status says."
    )
    description: str | None = Field(None, description="A line shown beside it; null for none.")


class ClosePullRequestsAction(_Request):
    kind: Literal["close_pull_requests"] = _kind("closes the task's open pull requests")
    drafts_only: StrictBool = Field(False, description="Whether it closes only the drafts among them.")
    comment: str | None = Field(
        None, description="What it writes on each one it closes, `{reason}` filled; null for nothing."
    )


class MergePullRequestsAction(_Request):
    kind: Literal["merge_pull_requests"] = _kind("merges the task's pull requests")


class RunCommandAction(_Request):
    kind: Literal["run_command"] = _kind("runs a command")
    command: list[str] = Field(min_length=1, description="The program and its arguments, each its own item.")
    result: Text | None = Field(
        None,
        description="The name of the check result the command prints on stdout, as one JSON object with `name`, `verdict` "
        "(`PASS` or `FAIL`), `headSha` and optional `details`; any other end records `ERROR`. Null records none.",
    )
    starts: Text | None = Field(
        None,
        description="The machine whose run the command starts, for a binding on a move of a machine or a release from "
        "waiting. From then until the machine's next step, at most the session start bound and unless the command fails, "
        "the task's holder may end its turn. Null starts none.",
    )


class CreateTaskAction(_Request):
    """File a task into the moment's milestone, on a moment with no task: `{milestone}` and `{milestone_title}` in its
    title, description, labels and Start Criteria subjects read as the milestone's key and title. With Start Criteria it parks
    in Waiting; `task_kind` is the task's `kind`."""

    kind: Literal["create_task"] = _kind("files a new task in the milestone")
    title: Text = Field(description="The new task's title.")
    type: str | None = Field(None, description="The new task's type, such as `bug`; null for the board's default.")
    task_kind: str = Field(description="The new task's `kind`, such as `execute`.")
    size: Size = Field(description="The new task's size in points.")
    labels: list[Text] = Field(default_factory=list, description="The new task's labels; empty for none.")
    description: str = Field("", description="The new task's brief, in Markdown; empty for none.")
    start_criteria: StartCriteria = Field(default_factory=list)


class AddCriterionAction(NewCriterion):
    """Add this acceptance criterion, unchecked, to the moment's task, once."""

    kind: Literal["add_criterion"] = _kind("adds an acceptance criterion to the task, once")
    #: One line: a checklist item is read back as its first, which would never match the policy's text again.
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\r\n]+$")] = Field(
        description="What the criterion says must be true, on one line."
    )


class AwaitMergeAction(_Request):
    """A hold, read rather than run: the task actor closes no task its binding's condition holds for while a pull request
    that is its work has not merged into the default branch since the task last opened. A close its criteria or final
    summary would make also waits for there to be one; a reasoned close and a failure owner's close do not."""

    kind: Literal["await_merge"] = _kind("holds the task from done until its pull requests merge")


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
    | AddCriterionAction
    | AwaitMergeAction,
    Field(discriminator="kind"),
]
#: The name of each kind of action.
ACTION_KINDS: tuple[str, ...] = tuple(
    get_args(each.model_fields["kind"].annotation)[0] for each in get_args(get_args(Action)[0])
)


class Refusal(_Request):
    """The outcome of a rule: the write is refused with `reason` (and `skill` to invoke) unless `unless_actor` made it."""

    reason: Text = Field(description="Why the write is refused, as its writer reads it.")
    skill: str = Field("", description="The skill that puts it right; empty when none does.")
    unless_actor: list[Text] = Field(
        default_factory=list, description="The writers the rule never refuses; empty when it refuses every writer."
    )


#: The hook points a write takes.
Hook = Annotated[TransitionHook | TaskChangeHook | ConditionHook | WriteHook, Field(discriminator="point")]


class Binding(_Request):
    """A hook point, and any `also`, a condition and one outcome: an `action` the engine runs, or a `refuse` that stops the
    write before it lands. A refusal's condition is when it refuses; an action's is when it acts."""

    name: Text
    hook: Hook
    also: Annotated[list[Hook], Field(min_length=1)] | None = Field(
        None,
        description="Further triggers the binding acts on beside `hook`: one change that meets several of them is acted "
        "on, or refused, once. Left out for none.",
    )
    condition: Condition | WriteCondition | None = None
    action: Action | None = None
    refuse: Refusal | None = None

    @model_validator(mode="after")
    def _one_outcome(self) -> Self:
        if (self.action is None) == (self.refuse is None):
            raise ValueError("a binding has an action or a refuse, and not both")
        if self.action is not None and self.condition is not None and not isinstance(self.condition, Condition):
            raise ValueError("an action binding's condition is {all|any|none: [blocks]} or left out")
        reads_event = isinstance(self.condition, Condition) and any(
            clause.subject == "event" for clause in self.condition.clauses()
        )
        for hook in [self.hook, *(self.also or [])]:
            if self.refuse is not None and hook.point != "write":
                raise ValueError("a refuse binding is on a write hook point")
            if isinstance(hook, ConditionHook) and hook.fact is None and self.condition is None:
                raise ValueError("a condition hook point takes a fact or a condition")
            if isinstance(hook, WriteHook) and self.refuse is None:
                raise ValueError("a write hook point takes a refuse outcome")
            # a lane move carries no fields, so only another machine's transition has them
            if reads_event and not (isinstance(hook, TransitionHook) and hook.machine != "board"):
                raise ValueError("an event clause is on a transition hook point of a machine other than board")
        if isinstance(self.action, AwaitMergeAction):
            self._holds_a_task()
        return self

    def _holds_a_task(self) -> None:
        """Refuse a hold that is not on a move into a board state, or tests more than the task's own fields; the store
        refuses one that names another state than done."""
        hook = self.hook
        into = (
            isinstance(hook, TransitionHook) and hook.machine == "board" and hook.to and not (hook.from_ or hook.event)
        )
        if self.also or not into:
            raise ValueError("an await_merge binding is on the transition of board into its done state alone")
        clauses = self.condition.clauses() if isinstance(self.condition, Condition) else ()
        if any(clause.subject != "task" or clause.field == "status" for clause in clauses):
            raise ValueError("an await_merge condition tests the task's fields, its status excepted")


class EngineRoles(_Request):
    """A policy's `roles` section: the role key each meaning the engine acts on names."""

    ready: Text | None = Field(
        None, description="The role of the state a task waits in to be picked up; null for none."
    )
    waiting: Text | None = Field(
        None, description="The role of the state a task waits in on something else; null for none."
    )
    working: Text | None = Field(None, description="The role of the state a session works a task in; null for none.")
    review: Text | None = Field(
        None, description="The role of the state a task waits in on its pull request; null for none."
    )
    attention: Text | None = Field(
        None, description="The role of the state a task waits in on a person; null for none."
    )


class PolicyDocument(_Request):
    """A whole policy: `POST /api/v1/policies` creates one, and `PATCH /api/v1/policies/{name}` changes only the fields it
    names. Off, none of its bindings act; with a `requires` adapter not enabled, they do not either."""

    name: Text
    on: StrictBool
    requires: list[Text] | None = None
    bindings: list[Binding]
    roles: EngineRoles | None = Field(default=None, description="The role key each meaning the engine acts on names.")

    @model_validator(mode="after")  # noqa: V105 -- pydantic runs it
    def _no_merge_criterion(self) -> Self:
        for binding in self.bindings:
            action = binding.action
            if isinstance(action, AddCriterionAction) and (action.machine, action.event) == (
                "pull-request",
                "PR_MERGED",
            ):
                raise ValueError("a merge is no acceptance criterion: hold the task with an await_merge action instead")
        return self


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
