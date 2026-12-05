"""A policy: its name, whether it is on and its bindings, each a hook point, a condition on stored data and one action
the engine provides. A write takes the document; a read answers it with the policy's `id` and `version`."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, StrictBool

from starpulse.contracts.api._base import _Api, _Request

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


class Clause(_Request):
    subject: Literal["task", "session", "pull_request"]
    field: Text
    op: Literal["is", "is_not", "in", "has", "set", "unset"]
    value: JsonValue = None


class Condition(_Request):
    all_: list[Clause] = Field(alias="all")


class SendMessageAction(_Request):
    kind: Literal["send_message"]
    text: Text


class StartSessionAction(_Request):
    kind: Literal["start_session"]
    prompt: Text | None = None


class PostEventAction(_Request):
    kind: Literal["post_event"]
    machine: Text
    event: Text


class SetTaskFieldAction(_Request):
    kind: Literal["set_task_field"]
    field: Text
    value: JsonValue


class OpenIncidentAction(_Request):
    kind: Literal["open_incident"]
    type: Text
    key: Text


class PauseSessionAction(_Request):
    kind: Literal["pause_session"]


class ResumeSessionAction(_Request):
    kind: Literal["resume_session"]


class StopSessionAction(_Request):
    kind: Literal["stop_session"]


class PostPullRequestStatusAction(_Request):
    kind: Literal["post_pull_request_status"]
    context: Text
    state: Literal["pending", "success", "failure"]
    description: str | None = None


class ClosePullRequestsAction(_Request):
    kind: Literal["close_pull_requests"]
    drafts_only: StrictBool = False
    comment: str | None = None


class EnqueuePullRequestsAction(_Request):
    kind: Literal["enqueue_pull_requests"]


class RunCommandAction(_Request):
    kind: Literal["run_command"]
    command: list[str] = Field(min_length=1)


Action = Annotated[
    SendMessageAction
    | StartSessionAction
    | PostEventAction
    | SetTaskFieldAction
    | OpenIncidentAction
    | PauseSessionAction
    | ResumeSessionAction
    | StopSessionAction
    | PostPullRequestStatusAction
    | ClosePullRequestsAction
    | EnqueuePullRequestsAction
    | RunCommandAction,
    Field(discriminator="kind"),
]


class Binding(_Request):
    name: Text
    hook: Annotated[TransitionHook | TaskChangeHook, Field(discriminator="point")]
    condition: Condition | None = None
    action: Action


class PolicyDocument(_Request):
    """What `PUT /api/policies/{name}` takes: the whole policy. Off, none of its bindings act."""

    name: Text
    on: StrictBool
    bindings: list[Binding]


class Policy(_Api):
    """A policy as the version that governs holds it. `version` is the hash of its name, `on` and bindings."""

    id: str
    name: str
    on: bool
    bindings: list[Binding]
    version: str


class PolicyPage(_Api):
    """`GET /api/policies`: one page of the policies by name, and how many the filters keep."""

    items: list[Policy]
    total: int


class PolicyRetired(_Api):
    policy: str
