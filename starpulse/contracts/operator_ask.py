"""The ask a park puts to the operator: four fields, stored on the task, and the paragraph they render as."""

import re
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import AfterValidator, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError, with_config
from pydantic_core import PydanticCustomError

__all__ = [
    "ANSWER",
    "AnswerChoice",
    "ASK",
    "AUTOMATED_NOTICE",
    "OperatorAnswer",
    "OperatorAsk",
    "RESTART_CHECKPOINT",
    "fallback_ask",
    "from_text",
    "NO_PROGRESS",
    "parse",
    "render",
    "SPENT_NUDGE",
    "SPENT_RESUME",
]

#: How the blocker of the task actor's ask for a holder still idle after its one nudge opens.
SPENT_NUDGE = "it settled idle again after its one nudge"
#: The blocker of its ask for a holder whose session ended again after its one resume with no progress.
SPENT_RESUME = "its session ended again after its one resume with no progress"
#: The blocker openings of the actor's no-progress asks: each asks only whether anyone is working on the task.
NO_PROGRESS = (SPENT_NUDGE, SPENT_RESUME)


#: The no-break space `render` puts before a question of several sentences, and after both labels when a field holds
#: one: it reads as a space, no one types it, and no field of an ask holds one.
_GAP = "\u00a0"


def _one_line(text: str) -> str:
    if "\n" in text:
        raise PydanticCustomError("one_line", "must be one line")
    return text


def _part(text: str) -> str:
    return _one_line(text).replace(_GAP, " ")


def _option(text: str) -> str:
    if ";" in text:
        raise PydanticCustomError("option_separator", "must not hold `;`, which separates the options")
    return _part(text)


def _question(text: str) -> str:
    _one_line(text)
    if not text.endswith("?"):
        raise PydanticCustomError("question_mark", "must end with a question mark")
    return text.replace(_GAP, " ")


_Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(_one_line)]
_Part = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(_part)]
_Option = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(_option)]
_Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(_question)]


class OperatorAsk(TypedDict):
    """What a park for the operator asks: what happened, the blocker that stops the work, the operator's two to five
    options (the first is the recommendation) and the one question only the operator can answer."""

    __pydantic_config__ = ConfigDict(extra="forbid")  # type: ignore[misc]  # pydantic reads it off a TypedDict
    happened: _Part
    blocker: _Part
    options: Annotated[list[_Option], Field(min_length=2, max_length=5)]
    question: _Question


#: The resume prompt of a restart opens with this; words that open with it are no operator answer.
AUTOMATED_NOTICE = "This is an automated message, not the operator, and it answers no ask."
#: The comment a restart posts before it stops a holder to resume the same session opens with this; the task actor
#: keeps the holder through that stop.
RESTART_CHECKPOINT = "Restart checkpoint "


def _typed(words: str) -> str:
    if words.startswith(AUTOMATED_NOTICE):
        raise PydanticCustomError("automated_message", "is an automated message, not the operator's words")
    return words


#: What an answer chooses: the first word of the words names an action, else `other`.
AnswerChoice = Literal["archive", "redeliver", "wait", "other"]


@with_config(ConfigDict(extra="forbid"))
class OperatorAnswer(TypedDict):
    """The operator's answer to the ask a task stores: where they wrote it (a message id or turn, not checked), their
    words and the choice they name. It meets the task's `operator_answer` criterion. `ask` is the paragraph the operator answered: an edit that names one
    is refused when the task no longer stores it, so an answer never meets a replacement ask."""

    citation: Annotated[_Line, StringConstraints(pattern=r"^[^()]*$")]  # the recorded line's parentheses delimit it
    words: Annotated[_Line, AfterValidator(_typed)]
    choice: AnswerChoice
    ask: NotRequired[_Line]


ASK = TypeAdapter(OperatorAsk)
ANSWER = TypeAdapter(OperatorAnswer)
_PARTS = re.compile(r"^(?P<happened>.*?)\bBlocker:(?P<blocker>.*?)\bOptions:(?P<rest>.*)$", re.DOTALL)
#: The same cut at the labels `render` marked, which a field's own text cannot hold.
_MARKED_PARTS = re.compile(_PARTS.pattern.replace(":", f":{_GAP}"), re.DOTALL)
_LINK_URL = re.compile(r"\]\([^)]*\)")  # a link's URL may hold a `?`, never a sentence end
_SENTENCE_END = re.compile(r"(?<=[.!])\s+")


def from_text(text: str) -> dict[str, Any]:
    """The fields of the paragraph `<what happened>. Blocker: <b>. Options: <a>; <b>. <Question>?`, each one the text
    holds; a field it lacks is absent, so the shape refuses it by name."""
    parts = _MARKED_PARTS.match(text.strip()) or _PARTS.match(text.strip())
    if parts is None:
        return {"happened": text.strip()}
    rest = parts["rest"].strip()
    unlinked = _LINK_URL.sub(lambda link: "]" + "_" * (len(link[0]) - 1), rest)
    marked = unlinked.find(_GAP)
    ends = [marked] if marked >= 0 else [end.start() for end in _SENTENCE_END.finditer(unlinked)]
    options, question = (rest[: ends[-1]], rest[ends[-1] :]) if ends else (rest, None)
    fields = {
        "happened": parts["happened"].strip().rstrip("."),
        "blocker": parts["blocker"].strip().rstrip("."),
        "options": [option.strip() for option in options.rstrip().removesuffix(".").split(";")],
    }
    return fields | ({"question": question.strip()} if question is not None else {})


def parse(text: str) -> OperatorAsk | None:
    """The ask `text` holds in full, else None."""
    try:
        return ASK.validate_python(from_text(text))
    except ValidationError:
        return None


def render(ask: OperatorAsk) -> str:
    """The paragraph the operator reads: `<what happened>. Blocker: <b>. Options: <a>; <b>. <Question>?`. A question
    of more than one sentence follows a no-break space, where `from_text` cuts it from the options. So do both labels
    when a field holds one that `from_text` would otherwise cut at."""
    question = ask["question"]
    gap = _GAP if _SENTENCE_END.search(question) else " "
    mark = _GAP if "Blocker:" in ask["happened"] or "Options:" in ask["blocker"] else " "
    lead = f"{ask['happened'].rstrip('. ')}. Blocker:{mark}{ask['blocker'].rstrip('. ')}."
    return f"{lead} Options:{mark}{'; '.join(ask['options'])}.{gap}{question}"


def pause_reason(ask: OperatorAsk | None) -> str:
    """The first line of the `ask`'s render, empty for no ask."""
    return render(ask).partition("\n")[0].strip() if ask else ""


def fallback_ask(paragraph: str) -> OperatorAsk:
    """The ask a paragraph that is no ask becomes: the fields it holds, the rest a default that names the gap."""
    default: OperatorAsk = {
        "happened": "It was parked for the operator",
        "blocker": "its text names no blocker",
        "options": ["Resume the work", "Close the task"],
        "question": "Which should it be?",
    }
    found = {key: value for key, value in from_text(paragraph).items() if value}
    ask = default | found | {"happened": found.get("happened", default["happened"]).rstrip(".")}
    try:
        return ASK.validate_python(ask)
    except ValidationError as refused:
        bad = {error["loc"][0] for error in refused.errors()}
        return ASK.validate_python(ask | {key: value for key, value in default.items() if key in bad})
