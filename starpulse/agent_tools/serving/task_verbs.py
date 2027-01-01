"""The verb tools of a task's writes: one small tool each to check a criterion, record risks, comment, ask the operator
or withdraw that ask, relay their answer and freeze or lift a freeze.

Each tool's schema holds only its own fields and its call is one `PATCH /api/v1/tasks/{id}` whose body holds only what the
tool writes, so none loads `board_edit`'s schema of every task field. A session holding a task names none: the call is
for the task it holds.
"""

from collections.abc import Callable, Mapping
from typing import Annotated, Any, Literal, Self, get_type_hints

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, create_model, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from starpulse.agent_tools.client import api_client
from starpulse.agent_tools.serving.openapi_tools import ApiTool
from starpulse.contracts.requests.tool_arguments import CHECKPOINT_FIELDS, AgentCheckpoint, Text, schema_of
from starpulse.contracts.tasks.operator_ask import AnswerChoice, Approval, OperatorAsk
from starpulse.contracts.tasks.risk import Risks

__all__ = ["verb_tools"]

_PATH = "/api/v1/tasks/{task}"
_TASK = "the task's key (`PROJ-45`)"
#: The actor of a comment in which a session records what a person said: not `agent`, so a task read keeps it.
_QUOTED = "quoted-by-agent"
_ASKED = {
    "happened": "what happened, on one line",
    "blocker": "what stops the work",
    "options": "the operator's choices, the recommendation first",
    "question": "the one question only the operator can answer",
}


def _true(lift: object) -> object:
    if lift is not True:  # a literal alone reads 1 as true, strict or not
        raise PydanticCustomError("not_true", "must be true")
    return lift


class _Verb(BaseModel):
    """A verb tool's arguments: a session holding a task may leave `task` out."""

    model_config = ConfigDict(extra="forbid")

    task: Text | SkipJsonSchema[None] = Field(None, description=_TASK)


class _Comment(_Verb):
    text: Text = Field(description="the comment")
    quotesPerson: bool = Field(
        False, description="true when the comment records what a person said; a task read never leaves it out"
    )


class _Check(_Verb):
    n: int = Field(ge=1, description="the criterion's number")
    evidence: Text = Field(description="the command run and its result")
    checked: bool = Field(True, description="false to uncheck (default: true)")


class _Risks(_Verb):
    risks: Risks = Field(description="the risks to add or change, each found by its name")


#: `OperatorAsk`'s own required fields, so what the tool refuses and what the board stores are one rule.
_ASK_FIELDS: dict[str, Any] = {
    name: (kind, Field(description=_ASKED[name]))
    for name, kind in get_type_hints(OperatorAsk, include_extras=True).items()
    if name in _ASKED
}
_SIGN_OFF = "an open sign-off criterion's number: answers keep the task parked until it is approved or struck"
_ASK_FIELDS["signOff"] = (Annotated[int, Field(ge=1)] | SkipJsonSchema[None], Field(None, description=_SIGN_OFF))
_ASK_FIELDS["checkpoint"] = (AgentCheckpoint, Field(description=CHECKPOINT_FIELDS))
_Ask = create_model("_Ask", __base__=_Verb, **_ASK_FIELDS)


class _Withdraw(_Verb):
    reason: Text = Field(description="why the question is moot, on one line")


class _Answer(_Verb):
    citation: Text = Field(
        description="where the operator wrote the words: a message id or turn, on one line with no parentheses"
    )
    words: Text = Field(description="the operator's own words, on one line; never an agent's")
    choice: AnswerChoice = Field(
        description="the action the operator chose, as you read their words; other for none of the three: it records their answer "
        "and the task actor resumes the task, and is pushback to restate and turn into a criterion only when the words "
        "reject or change the ask"
    )
    approves: Approval | SkipJsonSchema[None] = Field(
        None, description="the sign-off criterion their words approve: its number and the text they read"
    )


class _Freeze(_Verb):
    model_config = ConfigDict(json_schema_extra={"oneOf": [{"required": ["reason"]}, {"required": ["lift"]}]})

    reason: Text | SkipJsonSchema[None] = Field(None, description="why the task is frozen")
    lift: Annotated[Literal[True], BeforeValidator(_true)] | SkipJsonSchema[None] = Field(
        None, description="lift the freeze, naming no reason"
    )

    @model_validator(mode="after")  # noqa: V105 -- pydantic runs it
    def _one_of(self) -> Self:
        if (self.reason is None) == (self.lift is None):
            raise PydanticCustomError("freeze_one_of", "name `reason` to freeze or `lift` to lift it, one of the two")
        return self


def _comment(arguments: Mapping[str, Any], base: str) -> dict[str, Any]:
    return {"comment": arguments["text"]} | ({"actor": _QUOTED} if arguments.get("quotesPerson") else {})


def _check(arguments: Mapping[str, Any], base: str) -> dict[str, Any]:
    """The edit of the criteria list over the `etag` the board holds now, the evidence on the criterion it checks and
    the edit's comment."""
    task, n = arguments["task"], arguments["n"]
    found = api_client.get_task(base, task)
    held = (found or {}).get("criteria") or []
    if all(item["n"] != n for item in held):
        numbers = ", ".join(str(item["n"]) for item in held) or "none"
        raise api_client.CliError("not_found", f"{task} has no acceptance criterion {n}: it has {numbers}")
    checked = arguments.get("checked", True)
    # the board keeps what it holds, so a held `evidence` is not sent back; as read here its time is no longer text
    changed = [{key: value for key, value in item.items() if key != "evidence"} for item in held]
    given = {"evidence": {"words": arguments["evidence"]}} if checked else {}
    changed = [{**item, "checked": checked, **given} if item["n"] == n else item for item in changed]
    return {
        "etag": (found or {})["etag"],
        "changes": {"acceptanceCriteria": changed},
        "comment": arguments["evidence"],
    }


def _risks(arguments: Mapping[str, Any], base: str) -> dict[str, Any]:
    """The edit of the whole risk list over the `etag` the board holds now: a named risk takes the items given and keeps
    the rest, and a new name goes last."""
    task = arguments["task"]
    if (found := api_client.get_task(base, task)) is None:
        raise api_client.CliError("not_found", f"the board holds no task {task}")
    merged = {risk["name"]: risk for risk in found.get("risks") or []}
    for risk in arguments["risks"]:
        merged[risk["name"]] = {**merged.get(risk["name"], {}), **risk}
    return {"etag": found["etag"], "changes": {"risks": list(merged.values())}}


def _ask(arguments: Mapping[str, Any], base: str) -> dict[str, Any]:
    ask: OperatorAsk = {
        "happened": arguments["happened"],
        "blocker": arguments["blocker"],
        "options": arguments["options"],
        "question": arguments["question"],
    }
    if (sign_off := arguments.get("signOff")) is not None:
        ask["signOff"] = sign_off
    return {"changes": {"ask": ask, "parkNote": arguments["checkpoint"]}}


def _answer(arguments: Mapping[str, Any], base: str) -> dict[str, Any]:
    words = " ".join(arguments["words"].split())
    citation = arguments["citation"]
    answer = {"citation": citation, "words": words, "choice": arguments["choice"]}
    if (approves := arguments.get("approves")) is not None:
        answer["approves"] = approves
    return {"changes": {"answer": answer}, "comment": f"Operator answer ({citation}): {words}"}


def _freeze(arguments: Mapping[str, Any], base: str) -> dict[str, Any]:
    return {"changes": {"frozen": None if arguments.get("lift") else {"reason": arguments["reason"]}}}


def _verb(
    name: str,
    description: str,
    model: type[_Verb],
    body: Callable[[Mapping[str, Any], str], dict[str, Any]],
    *,
    held: bool,
) -> ApiTool:
    """`name` as a tool over `PATCH /api/v1/tasks/{task}`: a session on no task names the `task`, one holding a task is
    served the tool for it."""
    if not held:
        model = create_model(model.__name__, __base__=model, task=(Text, Field(description=_TASK)))
    return ApiTool(name, "PATCH", _PATH, description, schema_of(model), {"task": "path"}, body=body, model=model)


def verb_tools(held: bool) -> list[ApiTool]:
    """The verb tools, for a session that holds a task (`held`) or none."""
    return [
        _verb("board_comment", "Add a comment to the task.", _Comment, _comment, held=held),
        _verb(
            "board_check",
            "Check or uncheck one acceptance criterion in one write, recording the evidence (the command run and its "
            "result) on the criterion and as the task's comment. On a task that ships no PR, checking the last "
            "criterion closes it Done at once, so the board refuses that check until the final summary is recorded.",
            _Check,
            _check,
            held=held,
        ),
        _verb(
            "board_risks",
            "Record a task's risks: a name it already lists is changed, a new name is added, and every other risk stays. "
            'A changed risk keeps each item left out, so send `""` to clear one. An empty list records that a task '
            "whose risks were never written has none.",
            _Risks,
            _risks,
            held=held,
        ),
        _verb(
            "board_ask",
            "Park the task for the operator with one question only they can answer; the board stores it as the task's "
            "ask and the task actor moves the task to Needs attention. Call it before ending the turn that asks, and "
            "before that turn ends write the question in the chat, with what happened and the options; a wait that "
            "needs no operator is board_park. Its holder's ask on a task already in Needs attention replaces "
            "the stored one, which the operator no longer sees. When the operator's reply, in any session, settles the "
            "ask with nothing left to ask, call board_answer before other work, and park in that same turn when the "
            "answer means waiting; any other reply records nothing. Example: "
            '{"happened": "the deploy stalled", "blocker": "no maintenance window is named", '
            '"options": ["Deploy tonight (recommended)", "Wait for the weekend"], "question": "Which window?", '
            '"checkpoint": {"state": "built", "next": "deploy", "tried": "nothing", "files": "deploy.sh runs it"}}',
            _Ask,
            _ask,
            held=held,
        ),
        _verb(
            "board_withdraw_ask",
            "Withdraw the open ask of the Needs attention task you hold, with no new question: the board drops the ask "
            "and the task actor moves the task back In Progress. To ask a different question instead, call board_ask.",
            _Withdraw,
            lambda arguments, base: {"changes": {"ask": None}, "comment": arguments["reason"]},
            held=held,
        ),
        _verb(
            "board_answer",
            "Record the operator's answer to the ask the task stores, and the comment that quotes it.",
            _Answer,
            _answer,
            held=held,
        ),
        _verb(
            "board_freeze",
            "Freeze a task you do not hold, in its lane, with the reason, or lift its freeze. A freeze halts the "
            "holder, so the board refuses one of the task you hold: park it with board_park or board_ask.",
            _Freeze,
            _freeze,
            held=held,
        ),
    ]
