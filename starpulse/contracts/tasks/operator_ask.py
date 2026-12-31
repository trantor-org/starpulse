"""The ask a park puts to the operator: four typed fields, stored on the task, and the paragraph they display as."""

import re
from typing import Annotated, Literal, NotRequired, TypedDict

from pydantic import AfterValidator, ConfigDict, Field, StringConstraints, TypeAdapter, with_config
from pydantic_core import PydanticCustomError

from starpulse.contracts.values.task_values import Choice, LiftName

__all__ = [
    "ANSWER",
    "AnswerChoice",
    "Approval",
    "ASK",
    "AUTOMATED_NOTICE",
    "chat_line",
    "is_automated",
    "OperatorAnswer",
    "OperatorAsk",
    "Lift",
    "pending",
    "RESTART_CHECKPOINT",
    "StuckMark",
    "STUCK_MARK",
    "SPENT_NUDGE",
    "SPENT_REFUSAL",
    "SPENT_RESUME",
    "pause_reason",
    "render",
    "unasked",
]

#: How the blocker of the task actor's ask for a holder still silent after its one nudge opens.
SPENT_NUDGE = "it settled idle again after its one nudge"
#: The blocker of its ask for a holder whose session ended again after its one resume with no progress.
SPENT_RESUME = "its session ended again after its one resume with no progress"
#: The blocker of its ask for a holder that ended a turn again, with no progress, after its stop was refused.
SPENT_REFUSAL = "it ended its turn again with nothing declared and no progress"


def _one_line(text: str) -> str:
    if "\n" in text:
        raise PydanticCustomError("one_line", "must be one line")
    return text


_Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(_one_line)]


class OperatorAsk(TypedDict):
    """What a park for the operator asks: what happened, the blocker that stops the work, the operator's two to five
    options (the first is the recommendation) and the one question only the operator can answer. `signOff` numbers an
    open sign-off criterion: until it is approved or struck, an answer keeps the task in Needs attention.

    A program's ask may name what makes it moot, which drops it with no answer: `fixes`, once every one of these tasks
    is Done or Archived, and `alert`, once the alert rule of that name resolves."""

    __pydantic_config__ = ConfigDict(extra="forbid")  # type: ignore[misc]  # pydantic reads it off a TypedDict
    happened: Annotated[_Line, Field(description="What happened, on one line.")]
    blocker: Annotated[_Line, Field(description="What stops the work.")]
    options: Annotated[
        list[_Line],
        Field(min_length=2, max_length=5, description="What the operator can choose, the recommendation first."),
    ]
    question: Annotated[_Line, Field(description="The one question only the operator can answer.")]
    signOff: NotRequired[
        Annotated[
            int, Field(ge=1, description="The number of the open sign-off criterion it asks about; absent for none.")
        ]
    ]
    fixes: NotRequired[
        Annotated[
            list[_Line],
            Field(min_length=1, description="The tasks that settle it once all are done or archived; absent for none."),
        ]
    ]
    alert: NotRequired[
        Annotated[_Line, Field(description="The alert rule that settles it once it resolves; absent for none.")]
    ]


#: A prompt the board writes as a session's turn opens with this; words that open with it are no operator answer.
AUTOMATED_NOTICE = "This is an automated message, not the operator, and it answers no ask."
#: The comment a restart posts before it stops a holder to resume the same session opens with this: the resumed
#: session's handover, read by no program.
RESTART_CHECKPOINT = "Restart checkpoint "


#: A prompt may open with the start line, which hides no notice after it.
_AUTOMATED = re.compile(rf"(?:(?:Start|Resume) \S+\s+)?{re.escape(AUTOMATED_NOTICE)}")


def is_automated(words: str) -> bool:
    """Whether `words` opens with the board's notice, a start line before it or not."""
    return _AUTOMATED.match(words) is not None


def automated(lines: str) -> str:
    """`lines`, the board's own, as the prompt of a session that reads one as its user's turn."""
    return lines if lines.startswith(AUTOMATED_NOTICE) else f"{AUTOMATED_NOTICE} {lines}".rstrip()


def _typed(words: str) -> str:
    if is_automated(words):
        raise PydanticCustomError("automated_message", "is an automated message, not the operator's words")
    return words


#: What an answer chooses: the first word of the words names an action, else `other`.
AnswerChoice = Literal[Choice.ARCHIVE, Choice.REDELIVER, Choice.WAIT, Choice.OTHER]


@with_config(ConfigDict(extra="forbid"))
class Approval(TypedDict):
    """The sign-off criterion an approval approves: its number and its text as the approver read them. A criterion that
    changed since is not approved."""

    n: int
    text: str


@with_config(ConfigDict(extra="forbid"))
class OperatorAnswer(TypedDict):
    """The operator's answer to the ask a task stores: where they wrote it (a message id or turn, not checked), their
    words and the choice they name. It meets the task's `operator_answer` criterion. `ask` is the stored ask the operator
    answered: an edit that names one is refused when the task no longer stores it, so an answer never meets a
    replacement ask. `approves` names the sign-off criterion the words approve."""

    citation: Annotated[_Line, StringConstraints(pattern=r"^[^()]*$")]  # the recorded line's parentheses delimit it
    words: Annotated[_Line, AfterValidator(_typed)]
    choice: AnswerChoice
    ask: NotRequired[OperatorAsk]
    approves: NotRequired[Approval]


#: What lifts a stuck mark with no operator answer: a ready pull request, a wait or a finish that replaces it, or the
#: holder at work.
Lift = Literal[LiftName.PULL_REQUEST, LiftName.WAIT, LiftName.WORK, LiftName.SIGN_OFF]


@with_config(ConfigDict(extra="forbid"))
class StuckMark(TypedDict):
    """The mark of a task whose holder or work the task actor gave up on: what the operator reads and what lifts it."""

    ask: OperatorAsk
    lifted_by: list[Lift]


ASK = TypeAdapter(OperatorAsk)
ANSWER = TypeAdapter(OperatorAnswer)
STUCK_MARK = TypeAdapter(StuckMark)


def pending(ask: OperatorAsk | None, stuck: StuckMark | None) -> OperatorAsk | None:
    """What a task puts to the operator: its stuck mark's ask, else the one a session or the operator raised."""
    return stuck["ask"] if stuck else ask or None


def render(ask: OperatorAsk) -> str:
    """The paragraph the operator reads: `<what happened>. Blocker: <b>. Options: <a>; <b>. <Question>`. For display
    only: no code reads the fields back out of it."""
    lead = f"{ask['happened'].rstrip('. ')}. Blocker: {ask['blocker'].rstrip('. ')}."
    return f"{lead} Options: {'; '.join(ask['options'])}. {ask['question']}"


def chat_line(task: str, ask: OperatorAsk) -> str:
    """The line that has `task`'s session write the board's `ask` in its chat."""
    options = "\n".join(f"{number}. {option}" for number, option in enumerate(ask["options"], 1))
    return (
        f"{AUTOMATED_NOTICE} The board moved {task} to Needs attention with a question for the operator. Write it in "
        "the chat as your own message, then end your turn and wait.\n\n"
        f"What happened: {ask['happened']}\nBlocker: {ask['blocker']}\nOptions:\n{options}\n"
        f"Question: {ask['question']}"
    )


def pause_reason(ask: OperatorAsk | None) -> str:
    """The first line of the `ask`'s render, empty for no ask."""
    return render(ask).partition("\n")[0].strip() if ask else ""


def unasked(reason: str) -> OperatorAsk:
    """The ask of a move into Needs attention whose writer gave only free text (an operator's own move): that text,
    whole, is what happened, and the rest names the gap."""
    return {
        "happened": " ".join(reason.split()),
        "blocker": "its text names no blocker",
        "options": ["Resume the work", "Close the task"],
        "question": "Which should it be?",
    }
